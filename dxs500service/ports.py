# -*- coding: utf-8 -*-
"""Port manager: owner of each serial port and supervision of forwarding processes."""
from __future__ import print_function

import subprocess
import threading
import time

OWNER_FORWARDING = "forwarding_process"
OWNER_SERVICE = "service"
OWNER_UNUSED = "unused"


class TakeoverFailed(Exception):
    """The forwarding process of the port still runs. The service must not open the serial port."""


class SubprocessController(object):
    """Start and stop forwarding processes as operating-system processes."""

    # Seconds to wait for each stop stage: stop command, terminate(), kill().
    TIMEOUT_S = 5.0

    def __init__(self, timeout_s=TIMEOUT_S):
        """Use `timeout_s` seconds per stop stage. Only tests set another value."""
        self._processes = {}
        self._timeout_s = timeout_s

    def start(self, port_id, command):
        """Start the forwarding process of a port."""
        self._processes[port_id] = subprocess.Popen(command, close_fds=True)

    def stop(self, port_id, command):
        """Run the stop command. Then end the forwarding process that this controller started.

        The own process is ended also when the stop command fails. Return None,
        or a text that tells why the stop command failed. If the own process
        still runs after kill(), the controller keeps its handle: `is_running`
        then returns True.
        """
        error = self._run_stop_command(command)
        process = self._processes.get(port_id)
        if process is not None:
            for end in (process.terminate, process.kill):
                if process.poll() is not None:
                    break
                end()
                _wait(process, self._timeout_s)
            if process.poll() is not None:
                del self._processes[port_id]
        return error

    def _run_stop_command(self, command):
        """Run the stop command. Kill it if it hangs. Return None or the reason of a failure."""
        try:
            stopper = subprocess.Popen(command, close_fds=True)
        except Exception as error:
            return "cannot run the stop command: %s" % error
        if not _wait(stopper, self._timeout_s):
            stopper.kill()
            stopper.wait()
            return "the stop command timed out after %g s" % self._timeout_s
        if stopper.returncode != 0:
            return "the stop command ended with exit code %d" % stopper.returncode
        return None

    def is_running(self, port_id):
        """Return True if the forwarding process of the port still runs."""
        process = self._processes.get(port_id)
        return process is not None and process.poll() is None


def _wait(process, timeout_s):
    """Wait up to `timeout_s` seconds for a process to end. Return True if it ended.

    Python 2.7 has no timeout for Popen.wait(), so poll.
    """
    deadline = time.time() + timeout_s
    while process.poll() is None:
        if time.time() >= deadline:
            return False
        time.sleep(0.02)
    return True


def open_serial(device, line):
    """Open a serial device exclusively with the line settings of the port."""
    import serial  # Imported here: only a real port needs pyserial.

    return serial.Serial(
        port=device,
        baudrate=line["baudrate"],
        bytesize=line["bytesize"],
        parity=line["parity"],
        stopbits=line["stopbits"],
        timeout=0.05,
        # XON is evidence for the dialog, not flow control. Never consume it in the driver layer.
        xonxoff=False,
        rtscts=False,
        dsrdtr=False,
        exclusive=True,
    )


class PortManager(object):
    """Know the owner and job of each port. Keep each forwarding process alive.

    Port takeover: the first job of a port stops its forwarding process and
    opens the serial port. The service keeps the port until it stops.
    """

    def __init__(self, config, controller, log, serial_factory=open_serial):
        self._ports = config["ports"]
        self._controller = controller
        self._log = log
        self._serial_factory = serial_factory
        self._serial = {}
        # Held while a port changes its owner. The supervision must not interfere.
        self._takeover_lock = threading.Lock()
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
        for serial_port in self._serial.values():
            serial_port.close()
        self._serial.clear()

    def take_over(self, port_id, trace):
        """Return the open serial port. On the first call, stop the forwarding process first.

        Only the requested port changes. `trace` receives protocol lines.
        Raise TakeoverFailed if the forwarding process still runs after the
        stop: the port owner then stays `forwarding_process`. Raise another
        exception if the serial port does not open.
        """
        with self._takeover_lock:
            if port_id in self._serial:
                return self._serial[port_id]
            if self._owner[port_id] == OWNER_FORWARDING:
                trace.info("port takeover: stopping the forwarding process")
                if not self._stop_forwarding(port_id, trace):
                    # Two readers on one serial port steal each other's data. Never open it now.
                    reason = "the forwarding process still runs"
                    trace.error("port takeover failed: " + reason)
                    self._log.error("port takeover failed", port=port_id, error=reason)
                    raise TakeoverFailed(reason)
            port = self._ports[port_id]
            self._serial[port_id] = self._serial_factory(port["device"], port["line"])
            with self._lock:
                self._owner[port_id] = OWNER_SERVICE
            trace.info("port takeover: the service owns the serial port")
            self._log.info("port takeover", port=port_id)
            return self._serial[port_id]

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

    def _stop_forwarding(self, port_id, trace=None):
        """Stop the forwarding process of a port. Return True if it no longer runs.

        A failed stop command is only a warning: the controller still ends its
        own process. Only a process that still runs keeps the owner unchanged.
        `trace` (optional) receives protocol lines.
        """
        command = self._ports[port_id]["forwarding"]["stop"]
        try:
            error = self._controller.stop(port_id, command)
        except Exception as exception:
            error = str(exception) or exception.__class__.__name__
        if error:
            self._log.warning("forwarding process stop failed", port=port_id, error=error)
            if trace is not None:
                trace.warning("port takeover: the forwarding process stop failed: %s" % error)
        if self._controller.is_running(port_id):
            return False
        with self._lock:
            self._owner[port_id] = OWNER_UNUSED
        self._log.info("forwarding process stopped", port=port_id)
        return True

    def _supervise(self):
        while not self._stopped.wait(self._interval):
            with self._takeover_lock:
                self._supervise_once()

    def _supervise_once(self):
        """Restart each forwarding process that is not running. Skip taken-over ports."""
        for port_id in sorted(self._ports):
            if self._owner[port_id] == OWNER_SERVICE:
                continue
            if self._owner[port_id] == OWNER_FORWARDING:
                if self._controller.is_running(port_id):
                    continue
                self._log.warning("forwarding process died", port=port_id)
                with self._lock:
                    self._owner[port_id] = OWNER_UNUSED
            self._start_forwarding(port_id)
