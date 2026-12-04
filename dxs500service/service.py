# -*- coding: utf-8 -*-
"""Service life cycle: start, stop, crash, and restart events."""
from __future__ import print_function

import json
import os
import signal
import sys
import threading
import traceback

from dxs500service import config as config_module
from dxs500service import gelf, jobs, log as log_module, ports, server

EXIT_CRASH = 1
EXIT_CONFIG = 2
# Seconds that a service stop waits for the running jobs, unless the configuration sets it.
DEFAULT_SHUTDOWN_TIMEOUT_S = 10.0
STOP_IGNORED = "stop request ignored: the service is stopping"


def make_log(config, stream=None):
    """Return a Log that sends to the GELF server of `config` and writes to `stream`."""
    sender = gelf.GelfSender(
        config["gelf"]["host"], config["gelf"]["port"], config["gelf"]["facility"]
    )
    return log_module.Log(sender, stream)


class Service(object):
    """The service. It owns the port manager, the job manager, and the HTTP server."""

    def __init__(self, config, controller=None, restart_count=0, log=None, serial_factory=None):
        self.config = config
        self._restart_count = restart_count
        self._log = log or make_log(config)
        self._controller = controller or ports.SubprocessController()
        self._ports = ports.PortManager(
            config, self._controller, self._log, serial_factory or ports.open_serial
        )
        self._jobs = jobs.JobManager(config, self._ports, self._log)
        self._server = server.make_server(
            config["http"]["host"], config["http"]["port"], self._ports, self._jobs
        )
        self.http_port = self._server.server_address[1]
        self._stop_lock = threading.Lock()
        self._stop_started = False
        self._stopped = False

    def start(self):
        """Start the forwarding processes and the HTTP server."""
        self._log.info("service start", http_port=self.http_port)
        if self._restart_count:
            self._log.warning("service restart", restart_count=self._restart_count)
        self._ports.start(after_restart=bool(self._restart_count))
        server.serve_in_thread(self._server)

    def stop(self):
        """Stop the service. Do nothing if already stopped.

        Refuse new jobs and abort the running measurement jobs. Keep the HTTP
        server up until the jobs have ended or the shutdown timeout has run
        out. Then stop the HTTP server, close the serial ports, and stop the
        forwarding processes. A call during a stop (for example from a second
        signal) is logged and returns at once: it does not shorten the wait.
        """
        with self._stop_lock:
            if self._stop_started:
                if not self._stopped:
                    self._log.warning(STOP_IGNORED)
                return
            self._stop_started = True
        self._jobs.stop(self.config["limits"].get("shutdown_timeout_s", DEFAULT_SHUTDOWN_TIMEOUT_S))
        self._server.shutdown()
        self._server.server_close()
        self._ports.stop()
        self._log.info("service stop")
        self._stopped = True


def main(argv, controller=None, stderr=None, environ=None):
    """Run the service until a stop signal arrives. Return the exit code."""
    stderr = stderr or sys.stderr
    environ = os.environ if environ is None else environ
    if len(argv) != 1:
        stderr.write("usage: python -m dxs500service <config.json>\n")
        return EXIT_CONFIG
    try:
        config = config_module.load_config(argv[0])
    except config_module.ConfigError as error:
        _log_config_error(argv[0], error, stderr)
        return EXIT_CONFIG
    log = make_log(config, stderr)
    service = None
    try:
        restart_count = int(environ.get("DXS500_RESTART_COUNT", "0") or "0")
        service = Service(config, controller, restart_count, log)
        stop_event = threading.Event()

        def on_signal(*_):
            """Ask the main loop to stop the service (SIGTERM, SIGINT).

            A later signal only logs one line: it must not interrupt the stop,
            because an early close of the port does not stop a test. This
            handler does not call Service.stop(), so the line is not repeated.
            """
            if stop_event.is_set():
                log.warning(STOP_IGNORED)
            stop_event.set()

        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
        service.start()
        while not stop_event.wait(1.0):
            pass
    except KeyboardInterrupt:
        pass
    except Exception:
        log.error("service crash", full_message=traceback.format_exc())
        if service is not None:
            service.stop()
        return EXIT_CRASH
    if service is not None:
        service.stop()
    return 0


def _log_config_error(path, error, stderr):
    """Log a configuration error. Send it to GELF too, if the file gives a usable GELF setting."""
    log = log_module.Log(None, stderr)
    log.error("configuration error: %s" % error)
    try:
        with open(path) as config_file:
            gelf_config = json.load(config_file)["gelf"]
        sender = gelf.GelfSender(gelf_config["host"], gelf_config["port"], gelf_config["facility"])
    except Exception:
        return
    sender.send(log_module.ERROR, "configuration error", full_message=str(error))
