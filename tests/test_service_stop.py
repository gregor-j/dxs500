# -*- coding: utf-8 -*-
"""Service stop: abort of the running measurement jobs, the 503 response, and the shutdown timeout."""
from __future__ import print_function

import json
import threading
import urllib2

from tests.test_abort import AbortClient, AcHipotJob, GatedReplies, InsulationResistanceJob, messages
from tests.test_ac_hipot import IDLE, RUNNING


class StopClient(AbortClient):
    """Helpers for a test case of the service: stop the service and observe the stop."""

    def stop_in_background(self):
        """Call the service stop in a background thread, as the signal handler does. Return the thread."""
        thread = threading.Thread(target=self.service.stop)
        thread.daemon = True
        thread.start()
        return thread

    def assert_stop_completes(self, thread, timeout=5.0):
        """Wait for the end of the service stop."""
        thread.join(timeout)
        self.assertFalse(thread.is_alive(), "the service stop did not complete")
        self.assertIsNotNone(self.gelf.wait_for("service stop"))

    def job_messages(self, job_id):
        """Return the GELF messages of a job, in the order of arrival."""
        return [m["short_message"] for m in list(self.gelf.messages) if m.get("_job_id") == job_id]

    def wait_for_line(self, job_id, line):
        """Wait until the protocol of the running job contains `line` (read over HTTP)."""
        self.assertTrue(self.wait_until(
            lambda: line in messages(self.get("/api/v1/jobs/" + job_id)[1])), line)

    def gate(self, replies, gate_message):
        """Hold the reply to `gate_message` until the test opens the gate. Return the gate."""
        gated = GatedReplies(replies, gate_message)
        self.simulator("port-a").replies = gated
        self.addCleanup(gated.opened.set)
        return gated

    def start_gated(self, replies, gate_message):
        """Start a job and wait until the instrument holds its reply to `gate_message`.

        Return (job id, gate).
        """
        gated = self.gate(replies, gate_message)
        status, body = self.start()
        self.assertEqual(202, status, body)
        self.assertTrue(gated.reached.wait(3.0))
        return body["job_id"], gated

    def stop_at(self, gate_message):
        """Stop the service while the instrument holds its reply to `gate_message`.

        Return the job id after the stop completed.
        """
        job_id, gated = self.start_gated(self.replies(), gate_message)
        thread = self.stop_in_background()
        self.wait_for_line(job_id, STOP_REQUESTED)
        gated.opened.set()
        self.assert_stop_completes(thread)
        return job_id

    def assert_ended(self, job_id, state, cause):
        """Check the end of the job in its last protocol line (GELF)."""
        self.assertIn("job ended: state %s, cause %s" % (state, cause), self.job_messages(job_id))


STOP_REQUESTED = "abort requested: the service is stopping"


class StopScenarios(StopClient):
    """Service stop with a running job of one measurement job type."""

    def test_stop_during_the_global_configuration_sends_no_further_setting(self):
        job_id = self.stop_at(b"CONF\n")
        self.assertEqual([b"SRQ", b"CONF", b"QUIT", b"GTL"], self.sent()[-4:])
        self.assertNotIn(b"MEAS", self.sent())
        self.assert_ended(job_id, "aborted", "service_stopping")


    def test_stop_during_the_function_configuration_sends_no_further_setting(self):
        job_id = self.stop_at(b"PAR 7\n")
        self.assertEqual([b"PAR 7", b"QUIT", b"GTL"], self.sent()[-3:])
        self.assertNotIn(b"MEAS", self.sent())
        self.assert_ended(job_id, "aborted", "service_stopping")


class HttpDuringStopTest(StopClient, AcHipotJob):
    """The HTTP API while the service stops."""

    def start_readiness(self):
        return self.post("/api/v1/jobs", {
            "instrument": "dxs500", "port": "port-a", "type": "readiness", "context": {}})

    def test_new_job_returns_503_also_for_an_invalid_body(self):
        job_id, gated = self.start_gated(self.replies(), b"CONF\n")
        thread = self.stop_in_background()
        self.wait_for_line(job_id, STOP_REQUESTED)
        sent = self.sent()
        port_b = {"instrument": "dxs500", "port": "port-b", "type": "readiness", "context": {}}
        for body in (port_b, {"instrument": "unknown"}, [1, 2]):
            self.assertEqual((503, {"error": "service_stopping"}), self.post("/api/v1/jobs", body))
        request = urllib2.Request(self.base + "/api/v1/jobs", b"{not json")
        with self.assertRaises(urllib2.HTTPError) as raised:
            urllib2.urlopen(request, timeout=5)
        self.assertEqual(503, raised.exception.getcode())
        self.assertEqual({"error": "service_stopping"}, json.loads(raised.exception.read()))
        health = self.get("/api/v1/health")[1]
        self.assertEqual("forwarding_process", health["ports"]["port-b"]["owner"])
        self.assertEqual(job_id, health["ports"]["port-a"]["job_id"])
        self.assertEqual("running", self.get("/api/v1/jobs/" + job_id)[1]["state"])
        self.assertEqual(sent, self.sent())
        self.assertEqual([], self.simulator("port-b").messages())
        gated.opened.set()
        self.assert_stop_completes(thread)

    def test_readiness_check_runs_to_its_end(self):
        gated = self.gate(self.replies(), b"*IDN?\n")
        status, body = self.start_readiness()
        self.assertEqual(202, status, body)
        job_id = body["job_id"]
        self.assertTrue(gated.reached.wait(3.0))
        thread = self.stop_in_background()
        self.wait_for_line(job_id, "the service is stopping: a readiness check runs to its end")
        gated.opened.set()
        self.assert_stop_completes(thread)
        self.assertEqual([b"REM", b"*IDN?", b"*STB?", b"GTL"], self.sent())
        self.assert_ended(job_id, "completed", "None")
        self.assertNotIn(STOP_REQUESTED, self.job_messages(job_id))


class RunningTestScenarios(StopClient):
    """Service stop while the test of one measurement job type runs."""

    # Much longer than the wait of a test: the stop must not wait for the next status read.
    status_poll_interval_s = 30.0

    def start_running_test(self):
        """Start a job whose test keeps running. Return its id after the first status read of the test."""
        self.simulator("port-a").replies = self.replies(stb_sequence=(IDLE, IDLE, RUNNING))
        status, body = self.start()
        self.assertEqual(202, status, body)
        self.assertTrue(self.wait_until(lambda: self.sent().count(b"*STB?") >= 3))
        return body["job_id"]

    def test_stop_during_the_test_stops_at_once_and_runs_the_cleanup(self):
        job_id = self.start_running_test()
        self.assert_stop_completes(self.stop_in_background())
        self.assertEqual([b"MEAS", b"*STB?", b"STOP", b"QUIT", b"GTL"], self.sent()[-5:])
        self.assertEqual(1, self.sent().count(b"MEAS"))
        self.assert_ended(job_id, "aborted", "service_stopping")

    def test_stop_is_recorded_before_stop_is_sent(self):
        job_id = self.start_running_test()
        self.assert_stop_completes(self.stop_in_background())
        lines = self.job_messages(job_id)
        self.assertLess(lines.index(STOP_REQUESTED), lines.index("tx: STOP\\n"))


class AcHipotStopTest(StopScenarios, AcHipotJob):
    pass


class InsulationResistanceStopTest(StopScenarios, InsulationResistanceJob):
    pass


class AcHipotRunningTestStopTest(RunningTestScenarios, AcHipotJob):
    pass


class InsulationResistanceRunningTestStopTest(RunningTestScenarios, InsulationResistanceJob):
    pass
