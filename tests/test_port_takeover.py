# -*- coding: utf-8 -*-
"""Port takeover when the forwarding process does not stop cleanly."""
from __future__ import print_function

from tests.harness import ServiceTestCase


class TakeoverTestCase(ServiceTestCase):
    """Helpers to read the port owner and the protocol lines of a job."""

    def owner(self, port_id="port-a"):
        """Return the owner of the port, as the health endpoint shows it."""
        return self.get("/api/v1/health")[1]["ports"][port_id]["owner"]

    def messages(self, job, level=None):
        """Return the protocol line texts of a job. Use only lines of `level`, if set."""
        return [line["message"] for line in job["lines"] if level in (None, line["level"])]


class PortTakeoverTest(TakeoverTestCase):
    def assert_stop_failure_is_logged(self, job, error_text):
        """Check the warning in the protocol and the GELF event of a failed stop command."""
        self.assertTrue(any(error_text in message for message in self.messages(job, "warning")),
                        self.messages(job))
        message = self.gelf.wait_for("forwarding process stop failed")
        self.assertIsNotNone(message)
        self.assertEqual(4, message["level"])
        self.assertEqual("port-a", message["_port"])
        self.assertIn(error_text, message["_error"])

    def test_stop_command_that_exits_non_zero_still_takes_over_the_ended_process(self):
        # Seam: the fake controller simulates the failed stop command.
        self.controller.stop_errors["port-a"] = "the stop command ended with exit code 3"
        job = self.run_readiness()
        self.assertEqual("completed", job["state"])
        self.assert_stop_failure_is_logged(job, "exit code 3")
        self.assertEqual("service", self.owner())

    def test_stop_that_raises_still_takes_over_the_ended_process(self):
        # Seam: the fake controller simulates a stop that raises.
        self.controller.raising_stops.add("port-a")
        job = self.run_readiness()
        self.assertEqual("completed", job["state"])
        self.assert_stop_failure_is_logged(job, "cannot stop")
        self.assertEqual("service", self.owner())

    def test_forwarding_process_that_keeps_running_blocks_the_serial_port(self):
        # Seam: the fake controller simulates a process that survives the stop.
        self.controller.survives_stop.add("port-a")
        job = self.run_readiness()
        self.assertEqual("failed", job["state"])
        self.assertEqual("port_unavailable", job["cause"])
        # Seam: only the serial factory and the simulator show that nothing was opened or sent.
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
        self.controller.die("port-a")  # Seam: the fake controller simulates the death.
        # Condition: port-a was started a second time.
        self.assertTrue(self.wait_until(lambda: len(self.controller.starts("port-a")) == 2))
        # Condition: the health endpoint shows port-a owned by its forwarding process again.
        self.assertTrue(self.wait_until(lambda: self.owner() == "forwarding_process"))

        # The next job tries the takeover again.
        self.controller.survives_stop.clear()
        self.assertEqual("completed", self.run_readiness()["state"])
        self.assertEqual("service", self.owner())


class SerialPortDoesNotOpenTest(TakeoverTestCase):
    def _open_serial(self, device, line):
        """Record the open call, then fail as a busy serial device does."""
        self.opened.append((device, line))
        raise IOError("device busy")

    def test_owner_becomes_unused_and_supervision_restarts_the_forwarding_process(self):
        job = self.run_readiness()
        self.assertEqual("failed", job["state"])
        self.assertEqual("port_unavailable", job["cause"])
        # Condition: port-a was started a second time. Seam: start calls show only on the fake.
        self.assertTrue(self.wait_until(lambda: len(self.controller.starts("port-a")) == 2))
        # Condition: the health endpoint shows port-a owned by its forwarding process again.
        self.assertTrue(self.wait_until(lambda: self.owner() == "forwarding_process"))
