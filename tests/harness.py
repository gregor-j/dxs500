# -*- coding: utf-8 -*-
"""Test harness: start the service in this process and observe it from outside.

The harness gives a test configuration, a local UDP receiver for GELF messages,
and a fake forwarding-process controller that records start and stop calls.
Tests observe the service over HTTP and GELF.
"""
from __future__ import print_function

import json
import socket
import StringIO
import threading
import time
import unittest
import urllib2

from dxs500service import service
from tests.simulator import Dxs500Simulator


class GelfReceiver(object):
    """Collect GELF datagrams on a local UDP socket."""

    def __init__(self):
        """Listen on a free local port (`port`) in a background thread."""
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.settimeout(0.05)
        self.port = self._socket.getsockname()[1]
        self.messages = []
        self._running = True
        self._thread = threading.Thread(target=self._loop)
        self._thread.daemon = True
        self._thread.start()

    def _loop(self):
        """Receive datagrams until closed."""
        while self._running:
            try:
                data, _ = self._socket.recvfrom(65535)
            except socket.timeout:
                continue
            self.messages.append(json.loads(data.decode("utf-8")))

    def wait_for(self, short_message, timeout=3.0):
        """Return the first message with this short message, or None."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for message in list(self.messages):
                if message["short_message"] == short_message:
                    return message
            time.sleep(0.02)
        return None

    def close(self):
        """Stop receiving and release the socket."""
        self._running = False
        self._thread.join()
        self._socket.close()


class FakeController(object):
    """Record forwarding-process calls. A test can make a process die or a stop fail.

    - `failing_starts`: ports whose start raises.
    - `stop_errors`: port -> text that stop returns, as if the stop command failed.
    - `raising_stops`: ports whose stop raises (after the process ended, unless survives_stop).
    - `survives_stop`: ports whose process keeps running after stop.
    """

    def __init__(self):
        self.calls = []
        self.running = {}
        self.failing_starts = set()
        self.stop_errors = {}
        self.raising_stops = set()
        self.survives_stop = set()
        self._lock = threading.Lock()

    def start(self, port_id, command):
        """Record a start call. Fail if the port is in `failing_starts`."""
        with self._lock:
            self.calls.append(("start", port_id, list(command)))
            if port_id in self.failing_starts:
                raise OSError("cannot start")
            self.running[port_id] = True

    def stop(self, port_id, command):
        """Record a stop call. Return None or the error text of the stop command."""
        with self._lock:
            self.calls.append(("stop", port_id, list(command or [])))
            if port_id not in self.survives_stop:
                self.running[port_id] = False
            if port_id in self.raising_stops:
                raise OSError("cannot stop")
            return self.stop_errors.get(port_id)

    def is_running(self, port_id):
        """Return whether the fake process runs."""
        with self._lock:
            return self.running.get(port_id, False)

    def die(self, port_id):
        """Make the fake process of the port die."""
        with self._lock:
            self.running[port_id] = False

    def starts(self, port_id):
        """Return the start calls of the port."""
        return [c for c in list(self.calls) if c[0] == "start" and c[1] == port_id]


def make_config(gelf_port, ports=("port-a", "port-b")):
    """Return a valid test configuration that logs to the local GELF port."""
    config = {
        "ports": {},
        "http": {"host": "127.0.0.1", "port": 0},
        "gelf": {"host": "127.0.0.1", "port": gelf_port, "facility": "test-facility"},
        "limits": {
            "max_retries": 2,
            "command_timeout_s": 1.0,
            "job_timeout_s": 60.0,
            "supervise_interval_s": 0.05,
            "status_poll_interval_s": 0.01,
        },
    }
    for port_id in ports:
        config["ports"][port_id] = {
            "device": "/dev/test-" + port_id,
            "line": {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1},
            "forwarding": {
                "start": ["forward", "start", port_id],
                "stop": ["forward", "stop", port_id],
            },
        }
    return config


class ServiceTestCase(unittest.TestCase):
    """Base class: one running service per test."""

    restart_count = 0
    # Seconds between status reads while a test runs; None keeps the default of make_config.
    status_poll_interval_s = None
    # Seconds to wait for an acknowledgement or reply; None keeps the default of make_config.
    command_timeout_s = None
    # Seconds without a byte after which the dialog is synchronized again; None keeps the default.
    quiet_period_s = None
    # Seconds that a service stop waits for the running jobs; None keeps the default of the service.
    shutdown_timeout_s = None

    def setUp(self):
        """Start the service with a fake controller."""
        self.gelf = GelfReceiver()
        self.controller = FakeController()
        self.config = make_config(self.gelf.port)
        if self.status_poll_interval_s is not None:
            self.config["limits"]["status_poll_interval_s"] = self.status_poll_interval_s
        if self.command_timeout_s is not None:
            self.config["limits"]["command_timeout_s"] = self.command_timeout_s
        if self.quiet_period_s is not None:
            self.config["limits"]["quiet_period_s"] = self.quiet_period_s
        if self.shutdown_timeout_s is not None:
            self.config["limits"]["shutdown_timeout_s"] = self.shutdown_timeout_s
        # One simulator per serial device. `opened` records each open call (device, line).
        self.simulators = dict(
            (port["device"], Dxs500Simulator()) for port in self.config["ports"].values()
        )
        self.opened = []
        self.service = service.Service(
            self.config,
            controller=self.controller,
            restart_count=self.restart_count,
            serial_factory=self._open_serial,
            log=service.make_log(self.config, StringIO.StringIO()),
        )
        self.service.start()
        self.base = "http://127.0.0.1:%d" % self.service.http_port

    def _open_serial(self, device, line):
        """Return the simulator of the device instead of a real serial port."""
        self.opened.append((device, line))
        return self.simulators[device]

    def simulator(self, port_id):
        """Return the simulator of a configured port."""
        return self.simulators[self.config["ports"][port_id]["device"]]

    def tearDown(self):
        """Stop the service."""
        self.service.stop()
        self.gelf.close()

    def get(self, path):
        """Return (status, decoded JSON body, content type)."""
        try:
            response = urllib2.urlopen(self.base + path, timeout=5)
        except urllib2.HTTPError as error:
            response = error
        body = json.loads(response.read().decode("utf-8"))
        return response.getcode(), body, response.info().get("Content-Type")

    def post(self, path, body):
        """Post `body` as JSON. Return (status, decoded JSON body)."""
        request = urllib2.Request(
            self.base + path, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"}
        )
        try:
            response = urllib2.urlopen(request, timeout=5)
        except urllib2.HTTPError as error:
            response = error
        return response.getcode(), json.loads(response.read().decode("utf-8"))

    def run_readiness(self, port="port-a", context=None):
        """Start a readiness check and wait for its end. Return the final status."""
        status, body = self.post("/api/v1/jobs", {
            "instrument": "dxs500", "port": port, "type": "readiness", "context": context or {},
        })
        assert status == 202, (status, body)
        job_id = body["job_id"]
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/jobs/" + job_id)[1]["state"] != "running"))
        return self.get("/api/v1/jobs/" + job_id)[1]

    def wait_until(self, condition, timeout=3.0):
        """Return True as soon as `condition()` is true, False after `timeout` seconds."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return condition()
