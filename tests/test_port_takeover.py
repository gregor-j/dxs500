# -*- coding: utf-8 -*-
"""Port takeover when the forwarding process does not stop cleanly."""
from __future__ import print_function

from tests.harness import ServiceTestCase


class PortTakeoverTest(ServiceTestCase):
    def owner(self, port_id="port-a"):
        return self.get("/api/v1/health")[1]["ports"][port_id]["owner"]

    def messages(self, job, level=None):
        return [line["message"] for line in job["lines"] if level in (None, line["level"])]

    def assert_stop_failure_is_logged(self, job, error_text):
        self.assertTrue(any(error_text in message for message in self.messages(job, "warning")),
                        self.messages(job))
        message = self.gelf.wait_for("forwarding process stop failed")
        self.assertIsNotNone(message)
        self.assertEqual(4, message["level"])
        self.assertEqual("port-a", message["_port"])
        self.assertIn(error_text, message["_error"])

    def test_stop_command_that_exits_non_zero_still_takes_over_the_ended_process(self):
        self.controller.stop_errors["port-a"] = "the stop command ended with exit code 3"
        job = self.run_readiness()
        self.assertEqual("completed", job["state"])
        self.assert_stop_failure_is_logged(job, "exit code 3")
        self.assertEqual("service", self.owner())

    def test_stop_that_raises_still_takes_over_the_ended_process(self):
        self.controller.raising_stops.add("port-a")
        job = self.run_readiness()
        self.assertEqual("completed", job["state"])
        self.assert_stop_failure_is_logged(job, "cannot stop")
        self.assertEqual("service", self.owner())

    def test_forwarding_process_that_keeps_running_blocks_the_serial_port(self):
        self.controller.stubborn.add("port-a")
        job = self.run_readiness()
        self.assertEqual("failed", job["state"])
        self.assertEqual("port_unavailable", job["cause"])
        self.assertEqual([], self.opened)
        self.assertEqual(b"", self.simulator("port-a").received)
        reason = "the forwarding process still runs"
        self.assertTrue(any(reason in message for message in self.messages(job, "error")),
                        self.messages(job))
        message = self.gelf.wait_for("port takeover failed")
        self.assertIsNotNone(message)
        self.assertEqual("port-a", message["_port"])
        self.assertIn(reason, message["_error"])
        self.assertEqual("forwarding_process", self.owner())

        # Supervision continues: a dead forwarding process is started again.
        self.controller.die("port-a")
        self.assertTrue(self.wait_until(lambda: len(self.controller.starts("port-a")) == 2))
        self.assertTrue(self.wait_until(lambda: self.owner() == "forwarding_process"))

        # The next job tries the takeover again.
        self.controller.stubborn.clear()
        self.assertEqual("completed", self.run_readiness()["state"])
        self.assertEqual("service", self.owner())


class SerialPortDoesNotOpenTest(ServiceTestCase):
    def _open_serial(self, device, line):
        self.opened.append((device, line))
        raise IOError("device busy")

    def test_owner_becomes_unused_and_supervision_restarts_the_forwarding_process(self):
        job = self.run_readiness()
        self.assertEqual("failed", job["state"])
        self.assertEqual("port_unavailable", job["cause"])
        self.assertTrue(self.wait_until(lambda: len(self.controller.starts("port-a")) == 2))
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/health")[1]["ports"]["port-a"]["owner"] == "forwarding_process"))
