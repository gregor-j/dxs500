# -*- coding: utf-8 -*-
"""Safe end of measurement jobs: cause codes, cleanup, and bytes sent after an error."""
from __future__ import print_function

from dxs500service import ac_hipot, jobs
from tests import test_ac_hipot, test_insulation_resistance
from tests.test_ac_hipot import ENDED_PASS, IDLE, RUNNING, stb

# STB values: bit 0 interlock closed, bit 1 error, bit 2 running, bit 3 pass.
INTERLOCK_OPEN, ERROR = 0x00, 0x03
BEFORE_MEAS = [b"REM", b"*IDN?", b"*STB?"]


class SafeEndTests(object):
    """Scenarios for one job type. A subclass supplies the test case and the replies."""

    def replies(self, **kwargs):
        raise NotImplementedError

    def tail(self, count):
        return self.sent()[-count:]

    def test_open_interlock_before_meas(self):
        self.simulator("port-a").replies = self.replies(stb_sequence=(IDLE, INTERLOCK_OPEN))
        job = self.run_job()
        self.assertEqual(("failed", "interlock_open"), (job["state"], job["cause"]))
        self.assertEqual([b"*STB?", b"*ESR?", b"QUIT", b"GTL"], self.tail(4))
        self.assertNotIn(b"MEAS", self.sent())

    def test_instrument_error_before_meas(self):
        self.simulator("port-a").replies = self.replies(stb_sequence=(IDLE, ERROR))
        job = self.run_job()
        self.assertEqual(("failed", "instrument_error"), (job["state"], job["cause"]))
        self.assertEqual([b"*STB?", b"*ESR?", b"QUIT", b"GTL"], self.tail(4))
        self.assertNotIn(b"MEAS", self.sent())

    def test_dialog_error_before_meas(self):
        self.simulator("port-a").replies = self.replies(esr=0x20)
        job = self.run_job()
        self.assertEqual(("failed", "dialog_error"), (job["state"], job["cause"]))
        self.assertEqual([b"*STB?", b"*ESR?", b"QUIT", b"GTL"], self.tail(4))
        self.assertNotIn(b"MEAS", self.sent())

    def test_interlock_opens_during_the_test(self):
        self.simulator("port-a").replies = self.replies(
            stb_sequence=(IDLE, IDLE, RUNNING, INTERLOCK_OPEN))
        job = self.run_job()
        self.assertEqual("interlock_open", job["cause"])
        self.assertEqual([b"*STB?", b"STOP", b"QUIT", b"GTL"], self.tail(4))
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_instrument_error_during_the_test(self):
        self.simulator("port-a").replies = self.replies(stb_sequence=(IDLE, IDLE, RUNNING, ERROR))
        job = self.run_job()
        self.assertEqual("instrument_error", job["cause"])
        self.assertEqual([b"*STB?", b"STOP", b"QUIT", b"GTL"], self.tail(4))

    def test_dialog_error_after_the_test(self):
        replies = self.replies()
        replies[b"*ESR?\n"] = [b"#H80\r\x11", b"#H10\r\x11"]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual("dialog_error", job["cause"])
        self.assertEqual([b"*ESR?", b"STOP", b"QUIT", b"GTL"], self.tail(4))
        self.assertNotIn(b"MEAS?", self.sent())

    def test_stale_pass_bit_is_no_verdict_after_an_interlock_change(self):
        self.simulator("port-a").replies = self.replies(
            stb_sequence=(IDLE, IDLE, RUNNING, ENDED_PASS, INTERLOCK_OPEN | 0x08))
        job = self.run_job()
        self.assertEqual(("failed", "interlock_open"), (job["state"], job["cause"]))
        self.assertIsNone(job["result"])
        self.assertEqual([b"MEAS?", b"*STB?", b"STOP", b"QUIT", b"GTL"], self.tail(5))

    def test_stale_pass_bit_is_no_verdict_after_an_error(self):
        self.simulator("port-a").replies = self.replies(
            stb_sequence=(IDLE, IDLE, RUNNING, ENDED_PASS, ERROR | 0x08))
        job = self.run_job()
        self.assertEqual("instrument_error", job["cause"])
        self.assertIsNone(job["result"])

    def test_failed_cleanup_step_is_reported_and_stops_the_cleanup(self):
        replies = self.replies(stb_sequence=(IDLE, IDLE, RUNNING, INTERLOCK_OPEN))
        replies[b"STOP\n"] = b""
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual("interlock_open", job["cause"])
        # No byte follows the unanswered STOP.
        self.assertEqual(b"STOP", self.sent()[-1])
        messages = [line["message"] for line in job["lines"]]
        self.assertTrue([m for m in messages if m.startswith("cleanup step STOP failed")])
        self.assertFalse([m for m in messages if m.startswith("cleanup completed")])

    def test_successful_cleanup_is_reported(self):
        self.simulator("port-a").replies = self.replies(stb_sequence=(IDLE, IDLE, RUNNING, ERROR))
        job = self.run_job()
        messages = [line["message"] for line in job["lines"]]
        self.assertIn("cleanup completed: STOP, QUIT, GTL", messages)

    def test_lost_acknowledgement_after_meas_sends_nothing_more(self):
        replies = self.replies()
        replies[b"MEAS\n"] = b""
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual(b"MEAS", self.sent()[-1])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_lost_framing_after_meas_sends_nothing_more(self):
        replies = self.replies()
        replies[b"*STB?\n"] = [stb(IDLE), stb(IDLE), stb(RUNNING), b"#H0"]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual("communication_lost", job["cause"])
        self.assertEqual(b"*STB?", self.sent()[-1])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_malformed_status_reply_during_the_test_runs_the_cleanup(self):
        replies = self.replies()
        # A complete reply with the end byte and XON: the dialog stays synchronized.
        replies[b"*STB?\n"] = [stb(IDLE), stb(IDLE), stb(RUNNING), b"#HXY\r\x11"]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual([b"*STB?", b"STOP", b"QUIT", b"GTL"], self.tail(4))
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_malformed_event_reply_after_the_test_runs_the_cleanup(self):
        replies = self.replies()
        replies[b"*ESR?\n"] = [b"#H80\r\x11", b"garbage\r\x11"]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual([b"*ESR?", b"STOP", b"QUIT", b"GTL"], self.tail(4))
        self.assertNotIn(b"MEAS?", self.sent())

    def test_malformed_status_reply_for_the_verdict_runs_the_cleanup(self):
        replies = self.replies()
        replies[b"*STB?\n"] = [stb(IDLE), stb(IDLE), stb(RUNNING), stb(ENDED_PASS), b"#H\r\x11"]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertIsNone(job["result"])
        self.assertEqual([b"MEAS?", b"*STB?", b"STOP", b"QUIT", b"GTL"], self.tail(5))

    def test_lost_reply_to_the_measurement_query_sends_nothing_more(self):
        replies = self.replies()
        replies[b"MEAS?\n"] = b""
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual("communication_lost", job["cause"])
        self.assertEqual(b"MEAS?", self.sent()[-1])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_running_test_at_start_is_stopped_and_state_is_unclear(self):
        self.simulator("port-a").replies = self.replies(stb_sequence=(RUNNING,))
        job = self.run_job()
        self.assertEqual(("failed", "test_running_at_start"), (job["state"], job["cause"]))
        self.assertEqual(BEFORE_MEAS + [b"STOP", b"QUIT", b"GTL"], self.sent())
        self.assertTrue(job["result"]["state_unclear"])
        self.assertIn("unclear", job["result"]["message"])


class AcHipotSafeEndTest(SafeEndTests, test_ac_hipot.AcHipotTestCase):
    def replies(self, **kwargs):
        return test_ac_hipot.hipot_replies(**kwargs)


class InternalErrorTest(test_ac_hipot.AcHipotTestCase):
    """An internal error (a programming error) ends the job `internal_error` after the phase cleanup.

    The handler is central in the job runner, so the AC Hipot workflow covers all job types.
    """

    def inject(self, owner, name, after_call=True):
        """Replace `owner.name` by a function that raises an internal error.

        With `after_call`, the original function runs first, so that its bytes are sent.
        """
        original = getattr(owner, name)

        def broken(*args, **kwargs):
            if after_call:
                original(*args, **kwargs)
            raise ZeroDivisionError("injected internal error")
        setattr(owner, name, broken)
        self.addCleanup(setattr, owner, name, original)

    def test_internal_error_before_meas_runs_the_menu_cleanup(self):
        self.simulator("port-a").replies = test_ac_hipot.hipot_replies()
        self.inject(ac_hipot, "_check_registers")
        job = self.run_job()
        self.assertEqual(("failed", "internal_error"), (job["state"], job["cause"]))
        self.assertIsNone(job["result"])
        self.assertEqual([b"*STB?", b"*ESR?", b"QUIT", b"GTL"], self.tail(4))
        self.assertNotIn(b"MEAS", self.sent())

    def test_internal_error_after_meas_stops_the_test_and_states_that_the_state_is_unclear(self):
        self.simulator("port-a").replies = test_ac_hipot.hipot_replies()
        self.inject(ac_hipot, "_wait_for_end")
        job = self.run_job()
        self.assertEqual(("failed", "internal_error"), (job["state"], job["cause"]))
        self.assertEqual({"state_unclear": True,
                          "message": "an internal error occurred after MEAS; the test state is unclear"},
                         job["result"])
        self.assertEqual([b"STOP", b"QUIT", b"GTL"], self.tail(3))
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_internal_error_in_an_open_exchange_after_meas_sends_nothing_more(self):
        self.simulator("port-a").replies = test_ac_hipot.hipot_replies()
        original = jobs.Protocol.tx
        seen = {"meas": False}

        def broken_tx(protocol, data):
            # Raise when the first status read after MEAS starts, before its bytes are written.
            if seen["meas"] and data == b"*STB?\n":
                raise ZeroDivisionError("injected internal error")
            seen["meas"] = seen["meas"] or data == b"MEAS\n"
            original(protocol, data)
        jobs.Protocol.tx = broken_tx
        self.addCleanup(setattr, jobs.Protocol, "tx", original)
        job = self.run_job()
        self.assertEqual(("failed", "internal_error"), (job["state"], job["cause"]))
        self.assertTrue(job["result"]["state_unclear"])
        self.assertEqual(b"MEAS", self.sent()[-1])
        messages = [line["message"] for line in job["lines"]]
        self.assertIn("the dialog is not synchronized; nothing is sent", messages)

    def test_protocol_line_is_short_and_gelf_has_the_traceback(self):
        self.simulator("port-a").replies = test_ac_hipot.hipot_replies()
        self.inject(ac_hipot, "_check_registers")
        job = self.run_job()
        lines = [line["message"] for line in job["lines"] if line["message"].startswith("internal error")]
        self.assertEqual(["internal error: ZeroDivisionError: injected internal error"], lines)
        crash = self.gelf.wait_for("job crash")
        self.assertIsNotNone(crash)
        self.assertIn("Traceback", crash["full_message"])
        self.assertIn("injected internal error", crash["full_message"])
        self.assertEqual(job["id"], crash["_job_id"])

    def tail(self, count):
        return self.sent()[-count:]


class InsulationResistanceSafeEndTest(
        SafeEndTests, test_insulation_resistance.InsulationResistanceTestCase):
    def replies(self, **kwargs):
        return test_insulation_resistance.insulation_replies(**kwargs)
