# -*- coding: utf-8 -*-
"""Port manager: owner of each serial port and supervision of forwarding processes."""
from __future__ import print_function

import subprocess
import threading

OWNER_FORWARDING = "forwarding_process"
OWNER_SERVICE = "service"
OWNER_UNUSED = "unused"


class SubprocessController(object):
    """Start and stop forwarding processes as operating-system processes."""

    def __init__(self):
        self._processes = {}

    def start(self, port_id, command):
        """Start the forwarding process of a port."""
        self._processes[port_id] = subprocess.Popen(command, close_fds=True)

    def stop(self, port_id, command):
        """Run the configured stop command. Then end the process if it still runs."""
        subprocess.call(command)
        process = self._processes.pop(port_id, None)
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait()

    def is_running(self, port_id):
        """Return True if the forwarding process of the port still runs."""
        process = self._processes.get(port_id)
        return process is not None and process.poll() is None


class PortManager(object):
    """Know the owner and job of each port. Keep each forwarding process alive."""

    def __init__(self, config, controller, log):
        self._ports = config["ports"]
        self._controller = controller
        self._log = log
        self._interval = config["limits"]["supervise_interval_s"]
        self._owner = dict((port_id, OWNER_UNUSED) for port_id in self._ports)
        self._lock = threading.Lock()
        self._start_failing = set()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._supervise)
        self._thread.daemon = True

    def start(self, after_restart=False):
        """Start the forwarding process of every port. Then supervise them.

        A process that fails to start is retried on every supervision tick.

        After a service restart, a forwarding process of the crashed service
        can still run. Stop it first.
        """
        for port_id in sorted(self._ports):
            if after_restart:
                self._stop_forwarding(port_id)
            self._start_forwarding(port_id)
        self._thread.start()

    def stop(self):
        """Stop supervision and every forwarding process the manager owns."""
        self._stopped.set()
        if self._thread.is_alive():
            self._thread.join()
        for port_id in sorted(self._ports):
            if self._owner[port_id] == OWNER_FORWARDING:
                self._stop_forwarding(port_id)

    def snapshot(self):
        """Return the owner and job id of every port."""
        with self._lock:
            return dict(
                (port_id, {"owner": owner, "job_id": None})
                for port_id, owner in self._owner.items()
            )

    def _start_forwarding(self, port_id):
        command = self._ports[port_id]["forwarding"]["start"]
        try:
            self._controller.start(port_id, command)
        except Exception as error:
            # Log the first failure of a streak only. The next tick retries.
            if port_id not in self._start_failing:
                self._start_failing.add(port_id)
                self._log.error("forwarding process start failed", port=port_id, error=str(error))
            return False
        self._start_failing.discard(port_id)
        with self._lock:
            self._owner[port_id] = OWNER_FORWARDING
        self._log.info("forwarding process started", port=port_id)
        return True

    def _stop_forwarding(self, port_id):
        command = self._ports[port_id]["forwarding"]["stop"]
        try:
            self._controller.stop(port_id, command)
        except Exception as error:
            self._log.error("forwarding process stop failed", port=port_id, error=str(error))
        with self._lock:
            self._owner[port_id] = OWNER_UNUSED
        self._log.info("forwarding process stopped", port=port_id)

    def _supervise(self):
        while not self._stopped.wait(self._interval):
            for port_id in sorted(self._ports):
                if self._owner[port_id] == OWNER_FORWARDING:
                    if self._controller.is_running(port_id):
                        continue
                    self._log.warning("forwarding process died", port=port_id)
                    with self._lock:
                        self._owner[port_id] = OWNER_UNUSED
                self._start_forwarding(port_id)
