# -*- coding: utf-8 -*-
"""Unit tests for the real SubprocessController with real child processes.

Seam: the controller is the boundary to the operating system. The HTTP tests
use a fake controller, so only these tests show that a real forwarding
process ends.
"""
from __future__ import print_function

import os
import shutil
import sys
import tempfile
import time
import unittest

from dxs500service.ports import SubprocessController

# A forwarding process that ignores SIGTERM. It creates the file in argv[1] when it is ready.
STUBBORN = (
    "import signal, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "open(sys.argv[1], 'w').close()\n"
    "time.sleep(60)\n"
)


class SubprocessControllerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.controller = SubprocessController(timeout_s=0.3)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def start_sleeper(self):
        self.controller.start("port-a", ["sleep", "60"])
        self.assertTrue(self.controller.is_running("port-a"))

    def test_successful_stop_command_ends_the_forwarding_process(self):
        self.start_sleeper()
        self.assertIsNone(self.controller.stop("port-a", ["true"]))
        self.assertFalse(self.controller.is_running("port-a"))

    def test_failing_stop_command_is_reported_and_the_process_still_ends(self):
        self.start_sleeper()
        error = self.controller.stop("port-a", ["false"])
        self.assertIn("exit code 1", error)
        self.assertFalse(self.controller.is_running("port-a"))

    def test_missing_stop_executable_is_reported_and_the_process_still_ends(self):
        self.start_sleeper()
        error = self.controller.stop("port-a", ["/nonexistent/forward-stop"])
        self.assertIsNotNone(error)
        self.assertFalse(self.controller.is_running("port-a"))

    def test_hanging_stop_command_is_killed_and_the_process_still_ends(self):
        self.start_sleeper()
        started = time.time()
        error = self.controller.stop("port-a", ["sleep", "60"])
        self.assertLess(time.time() - started, 5)
        self.assertIn("timed out", error)
        self.assertFalse(self.controller.is_running("port-a"))

    def test_process_that_ignores_sigterm_is_killed(self):
        ready = os.path.join(self.dir, "ready")
        self.controller.start("port-a", [sys.executable, "-c", STUBBORN, ready])
        deadline = time.time() + 5
        while not os.path.exists(ready) and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(ready))
        self.assertIsNone(self.controller.stop("port-a", ["true"]))
        self.assertFalse(self.controller.is_running("port-a"))

    def test_stop_without_own_process_runs_only_the_stop_command(self):
        marker = os.path.join(self.dir, "stopped")
        self.assertIsNone(self.controller.stop("port-a", ["touch", marker]))
        self.assertTrue(os.path.exists(marker))
        self.assertFalse(self.controller.is_running("port-a"))
