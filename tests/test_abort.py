# -*- coding: utf-8 -*-
"""Abort of a job through the API: STOP at once, cleanup, and the state `aborted`."""
from __future__ import print_function

import threading
import time

from tests import test_ac_hipot, test_insulation_resistance
from tests.harness import ServiceTestCase
from tests.test_ac_hipot import IDLE, RUNNING


class AbortApiTest(ServiceTestCase):
    def abort(self, job_id):
        return self.post("/api/v1/jobs/%s/abort" % job_id, {})

    def test_abort_of_an_unknown_job_returns_404(self):
        status, body = self.abort("unknown")
        self.assertEqual((404, {"error": "unknown_job"}), (status, body))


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


class AbortTests(object):
    """Abort scenarios for one measurement job type. A subclass supplies the job and the replies."""

    # Much longer than the wait of a test: an abort must not wait for the next status read.
    status_poll_interval_s = 30.0

    def replies(self, **kwargs):
        raise NotImplementedError

    def abort(self, job_id):
        return self.post("/api/v1/jobs/%s/abort" % job_id, {})

    def start_running_test(self):
        """Start a job whose test keeps running. Return its id after the first status read of the test.

        The parameters of the job type set a ramp (rise time) of 2 s and a hold time of 3 s.
        """
        self.simulator("port-a").replies = self.replies(stb_sequence=(IDLE, IDLE, RUNNING))
        status, body = self.start()
        self.assertEqual(202, status, body)
        self.assertTrue(self.wait_until(lambda: self.sent().count(b"*STB?") >= 3))
        return body["job_id"]

    def final(self, job_id):
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/jobs/" + job_id)[1]["state"] != "running"))
        return self.get("/api/v1/jobs/" + job_id)[1]

    def assert_stopped_and_aborted(self, job):
        self.assertEqual(("aborted", "aborted_by_client"), (job["state"], job["cause"]))
        self.assertEqual([b"MEAS", b"*STB?", b"STOP", b"QUIT", b"GTL"], self.sent()[-5:])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_abort_during_the_ramp_stops_at_once_and_ends_aborted(self):
        job_id = self.start_running_test()
        status, body = self.abort(job_id)
        self.assertEqual(200, status)
        self.assertEqual(job_id, body["id"])
        self.assert_stopped_and_aborted(self.final(job_id))

    def test_unacknowledged_stop_after_an_abort_is_reported_and_ends_the_cleanup(self):
        job_id = self.start_running_test()
        self.simulator("port-a").replies[b"STOP\n"] = b""
        self.abort(job_id)
        job = self.final(job_id)
        self.assertEqual(("aborted", "aborted_by_client"), (job["state"], job["cause"]))
        self.assertEqual(b"STOP", self.sent()[-1])
        messages = [line["message"] for line in job["lines"]]
        self.assertTrue([m for m in messages if m.startswith("cleanup step STOP failed")])
        self.assertFalse([m for m in messages if m.startswith("cleanup completed")])

    def abort_at(self, gate_message):
        """Start a job, abort it while the instrument answers `gate_message`, and return the final status."""
        replies = GatedReplies(self.replies(), gate_message)
        self.simulator("port-a").replies = replies
        status, body = self.start()
        self.assertEqual(202, status, body)
        self.assertTrue(replies.reached.wait(3.0))
        self.abort(body["job_id"])
        replies.opened.set()
        return self.final(body["job_id"])

    def test_abort_during_the_configuration_sends_no_meas_and_no_stop(self):
        job = self.abort_at(b"PAR 7\n")
        self.assertEqual(("aborted", "aborted_by_client"), (job["state"], job["cause"]))
        self.assertEqual([b"*STB?", b"*ESR?", b"QUIT", b"GTL"], self.sent()[-4:])
        self.assertNotIn(b"MEAS", self.sent())
        self.assertNotIn(b"STOP", self.sent())

    def test_abort_during_the_identification_sends_no_configuration(self):
        job = self.abort_at(b"*IDN?\n")
        self.assertEqual(("aborted", "aborted_by_client"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?", b"*STB?", b"GTL"], self.sent())

    def test_abort_during_the_hold_time_stops_at_once_and_ends_aborted(self):
        job_id = self.start_running_test()
        # The ramp of 2 s is over; the hold time runs.
        time.sleep(2.3)
        self.abort(job_id)
        self.assert_stopped_and_aborted(self.final(job_id))


class EndedJobTests(object):
    """Scenarios without an abort of a running test. A subclass supplies the job and the replies."""

    def replies(self, **kwargs):
        raise NotImplementedError

    def abort(self, job_id):
        return self.post("/api/v1/jobs/%s/abort" % job_id, {})

    def port_is_free(self):
        return self.get("/api/v1/health")[1]["ports"]["port-a"]["job_id"] is None

    def test_abort_after_the_end_changes_nothing_and_returns_the_status(self):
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

    def test_job_without_status_polls_runs_to_its_normal_end(self):
        self.simulator("port-a").replies = self.replies()
        status, body = self.start()
        self.assertEqual(202, status, body)
        # No status request until the port is free again: there is no heartbeat timeout.
        self.assertTrue(self.wait_until(self.port_is_free))
        job = self.get("/api/v1/jobs/" + body["job_id"])[1]
        self.assertEqual(("completed", "pass"), (job["state"], job["result"]["verdict"]))
        self.assertEqual([b"STOP", b"QUIT", b"GTL"], self.sent()[-3:])


class AcHipotAbortTest(AbortTests, test_ac_hipot.AcHipotTestCase):
    def replies(self, **kwargs):
        return test_ac_hipot.hipot_replies(**kwargs)


class AcHipotEndedJobTest(EndedJobTests, test_ac_hipot.AcHipotTestCase):
    def replies(self, **kwargs):
        return test_ac_hipot.hipot_replies(**kwargs)


class InsulationResistanceEndedJobTest(
        EndedJobTests, test_insulation_resistance.InsulationResistanceTestCase):
    def replies(self, **kwargs):
        return test_insulation_resistance.insulation_replies(**kwargs)


class InsulationResistanceAbortTest(
        AbortTests, test_insulation_resistance.InsulationResistanceTestCase):
    def replies(self, **kwargs):
        return test_insulation_resistance.insulation_replies(**kwargs)
