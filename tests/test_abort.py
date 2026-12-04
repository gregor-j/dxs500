# -*- coding: utf-8 -*-
"""Abort of a job through the API: STOP at once, cleanup, and the state `aborted`."""
from __future__ import print_function

import threading
import time

from tests import test_ac_hipot, test_insulation_resistance
from tests.harness import ServiceTestCase
from tests.simulator import default_replies
from tests.test_ac_hipot import IDLE, RUNNING


class GatedReplies(dict):
    """Replies that hold the answer to one message until the test opens the gate."""

    def __init__(self, replies, gate_message):
        dict.__init__(self, replies)
        self._gate_message = gate_message
        self.reached = threading.Event()
        self.opened = threading.Event()

    def get(self, message, default=None):
        if message == self._gate_message:
            self.reached.set()
            self.opened.wait(3.0)
        return dict.get(self, message, default)


class AbortClient(object):
    """Helpers for a test case of the service: abort a job and read its end."""

    def abort(self, job_id):
        """Post an abort for `job_id`. Return (HTTP status, body)."""
        return self.post("/api/v1/jobs/%s/abort" % job_id, {})

    def final(self, job_id):
        """Wait until the job has ended. Return its status."""
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/jobs/" + job_id)[1]["state"] != "running"))
        return self.get("/api/v1/jobs/" + job_id)[1]

    def abort_at(self, replies, gate_message, start):
        """Start a job with `start()`, abort it while the instrument answers `gate_message`.

        Return the final status of the job.
        """
        gated = GatedReplies(replies, gate_message)
        self.simulator("port-a").replies = gated
        status, body = start()
        self.assertEqual(202, status, body)
        self.assertTrue(gated.reached.wait(3.0))
        self.abort(body["job_id"])
        gated.opened.set()
        return self.final(body["job_id"])


def messages(job):
    """Return the protocol messages of a job status."""
    return [line["message"] for line in job["lines"]]


class AbortApiTest(AbortClient, ServiceTestCase):
    def start_readiness(self):
        return self.post("/api/v1/jobs", {
            "instrument": "dxs500", "port": "port-a", "type": "readiness", "context": {}})

    def test_abort_of_an_unknown_job_returns_404(self):
        status, body = self.abort("unknown")
        self.assertEqual((404, {"error": "unknown_job"}), (status, body))

    def test_readiness_check_ignores_the_abort_and_runs_to_its_end(self):
        job = self.abort_at(default_replies(), b"*IDN?\n", self.start_readiness)
        self.assertEqual(("completed", None), (job["state"], job["cause"]))
        self.assertIn("abort ignored: a readiness check always runs to its end", messages(job))
        self.assertNotIn("abort requested by the client application", messages(job))


class JobTypeScenarios(AbortClient):
    """Scenarios for one measurement job type.

    A job class (for example AcHipotJob) supplies `start`, `sent`, and `replies`.
    """

    def assert_aborted(self, job, tail):
        """Check the state `aborted`, the last messages to the instrument, and at most one `MEAS`."""
        self.assertEqual(("aborted", "aborted_by_client"), (job["state"], job["cause"]))
        self.assertEqual(tail, self.sent()[-len(tail):])
        self.assertLessEqual(self.sent().count(b"MEAS"), 1)


class AbortTests(JobTypeScenarios):
    """Abort of a running job of one measurement job type."""

    # Much longer than the wait of a test: an abort must not wait for the next status read.
    status_poll_interval_s = 30.0

    def start_running_test(self):
        """Start a job whose test keeps running. Return its id after the first status read of the test.

        The parameters of the job type set a ramp (rise time) of 2 s and a hold time of 3 s.
        """
        self.simulator("port-a").replies = self.replies(stb_sequence=(IDLE, IDLE, RUNNING))
        status, body = self.start()
        self.assertEqual(202, status, body)
        self.assertTrue(self.wait_until(lambda: self.sent().count(b"*STB?") >= 3))
        return body["job_id"]

    def assert_stopped_and_aborted(self, job):
        """Check that STOP, QUIT, and GTL followed the last status read and that the job ended aborted."""
        self.assert_aborted(job, [b"MEAS", b"*STB?", b"STOP", b"QUIT", b"GTL"])

    def test_abort_during_the_ramp_stops_at_once_and_ends_aborted(self):
        job_id = self.start_running_test()
        status, body = self.abort(job_id)
        self.assertEqual(200, status)
        self.assertEqual(job_id, body["id"])
        self.assert_stopped_and_aborted(self.final(job_id))

    def test_abort_during_the_hold_time_stops_at_once_and_ends_aborted(self):
        job_id = self.start_running_test()
        # The ramp of 2 s is over; the hold time runs.
        time.sleep(2.3)
        self.abort(job_id)
        self.assert_stopped_and_aborted(self.final(job_id))

    def test_abort_is_recorded_before_stop_and_is_not_an_error(self):
        job_id = self.start_running_test()
        self.abort(job_id)
        job = self.final(job_id)
        lines = messages(job)
        self.assertLess(lines.index("abort requested by the client application"),
                        [m.startswith("tx: STOP") for m in lines].index(True))
        self.assertEqual([], [line for line in job["lines"] if line["level"] == "error"])

    def test_unacknowledged_stop_after_an_abort_is_reported_and_ends_the_cleanup(self):
        job_id = self.start_running_test()
        self.simulator("port-a").replies[b"STOP\n"] = b""
        self.abort(job_id)
        job = self.final(job_id)
        self.assert_aborted(job, [b"MEAS", b"*STB?", b"STOP"])
        self.assertTrue([m for m in messages(job) if m.startswith("cleanup step STOP failed")])
        self.assertFalse([m for m in messages(job) if m.startswith("cleanup completed")])

    def test_abort_during_the_global_configuration_sends_no_further_setting(self):
        job = self.abort_at(self.replies(), b"CONF\n", self.start)
        self.assert_aborted(job, [b"SRQ", b"CONF", b"QUIT", b"GTL"])
        self.assertEqual(1, self.sent().count(b"QUIT"))

    def test_abort_during_the_function_configuration_sends_no_further_setting(self):
        job = self.abort_at(self.replies(), b"PAR 7\n", self.start)
        self.assert_aborted(job, [b"PAR 7", b"QUIT", b"GTL"])
        self.assertNotIn(b"*ESR?", self.sent())
        self.assertNotIn(b"STOP", self.sent())

    def test_abort_during_the_identification_sends_no_configuration(self):
        job = self.abort_at(self.replies(), b"*IDN?\n", self.start)
        self.assert_aborted(job, [b"REM", b"*IDN?", b"*STB?", b"GTL"])
        self.assertEqual(4, len(self.sent()))


class EndedTestTests(JobTypeScenarios):
    """An abort after the end of the test, and a job without status reads."""

    def port_is_free(self):
        return self.get("/api/v1/health")[1]["ports"]["port-a"]["job_id"] is None

    def test_abort_after_the_end_of_the_job_changes_nothing_and_returns_the_status(self):
        self.simulator("port-a").replies = self.replies()
        status, body = self.start()
        job_id = body["job_id"]
        self.assertTrue(self.wait_until(self.port_is_free))
        before = self.get("/api/v1/jobs/" + job_id)[1]
        sent = self.sent()
        status, body = self.abort(job_id)
        self.assertEqual((200, before), (status, body))
        self.assertEqual("completed", body["state"])
        self.assertEqual(before, self.get("/api/v1/jobs/" + job_id)[1])
        self.assertEqual(sent, self.sent())

    def test_abort_after_the_end_of_the_test_is_ignored_and_logged(self):
        job = self.abort_at(self.replies(), b"MEAS?\n", self.start)
        self.assertEqual(("completed", "pass"), (job["state"], job["result"]["verdict"]))
        self.assertIn("abort ignored: the test had already ended", messages(job))
        self.assertEqual([b"STOP", b"QUIT", b"GTL"], self.sent()[-3:])

    def test_job_without_status_polls_runs_to_its_normal_end(self):
        self.simulator("port-a").replies = self.replies()
        status, body = self.start()
        self.assertEqual(202, status, body)
        # No status request until the port is free again: there is no heartbeat timeout.
        self.assertTrue(self.wait_until(self.port_is_free))
        job = self.get("/api/v1/jobs/" + body["job_id"])[1]
        self.assertEqual(("completed", "pass"), (job["state"], job["result"]["verdict"]))
        self.assertEqual([b"STOP", b"QUIT", b"GTL"], self.sent()[-3:])


class AcHipotJob(test_ac_hipot.AcHipotTestCase):
    """An `ac_hipot` job and its instrument replies."""

    def replies(self, **kwargs):
        return test_ac_hipot.hipot_replies(**kwargs)


class InsulationResistanceJob(test_insulation_resistance.InsulationResistanceTestCase):
    """An `insulation_resistance` job and its instrument replies."""

    def replies(self, **kwargs):
        return test_insulation_resistance.insulation_replies(**kwargs)


class AcHipotAbortTest(AbortTests, AcHipotJob):
    pass


class InsulationResistanceAbortTest(AbortTests, InsulationResistanceJob):
    pass


class AcHipotEndedTestTest(EndedTestTests, AcHipotJob):
    pass


class InsulationResistanceEndedTestTest(EndedTestTests, InsulationResistanceJob):
    pass
