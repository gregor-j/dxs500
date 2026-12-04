# -*- coding: utf-8 -*-
"""Bounded retry of communication steps before MEAS (the test configuration allows 2 retries)."""
from __future__ import print_function

import threading
import time

from tests.harness import ServiceTestCase
from tests import test_ac_hipot, test_insulation_resistance
from tests.test_abort import AbortClient
from tests.simulator import CR, XON
from tests.test_ac_hipot import IDLE, RUNNING, stb


def messages_of(job):
    return [line["message"] for line in job["lines"]]


class ReadinessRetryTest(ServiceTestCase):
    command_timeout_s = 0.3

    def test_recovered_rem_timeout(self):
        simulator = self.simulator("port-a")
        # The first REM gets no acknowledgement; the second one does.
        simulator.replies[b"REM\n"] = [b"", XON]
        job = self.run_readiness()
        self.assertEqual(("completed", None), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"REM", b"*IDN?", b"*STB?", b"GTL"], simulator.messages())
        messages = messages_of(job)
        self.assertTrue([m for m in messages if m.startswith("step REM failed on attempt 1 of 3")])
        self.assertIn("communication synchronized again", messages)
        self.assertIn("repeating step REM: attempt 2 of 3", messages)

    def test_stray_bytes_before_identification(self):
        simulator = self.simulator("port-a")
        identity = b"SEFELEC,DXS500,0001,V1.00" + CR + XON
        # Stray high bytes come before the first reply of *IDN?.
        simulator.replies[b"*IDN?\n"] = [b"\xfe\xff" + identity, identity]
        job = self.run_readiness()
        self.assertEqual(("completed", None), (job["state"], job["cause"]))
        self.assertEqual("DXS500", job["instrument"]["model"])
        self.assertEqual([b"REM", b"*IDN?", b"*IDN?", b"*STB?", b"GTL"], simulator.messages())
        messages = messages_of(job)
        self.assertIn("rx: \\xfe\\xffSEFELEC,DXS500,0001,V1.00\\r", messages)
        self.assertIn("repeating step *IDN?: attempt 2 of 3", messages)

    def test_exhausted_limit_ends_communication_lost_after_cleanup(self):
        simulator = self.simulator("port-a")
        simulator.replies[b"REM\n"] = b""
        job = self.run_readiness()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        # One attempt and two repetitions, then the cleanup of the error path.
        self.assertEqual([b"REM", b"REM", b"REM", b"GTL"], simulator.messages())
        messages = messages_of(job)
        self.assertEqual(3, len([m for m in messages if m.startswith("step REM failed on attempt")]))
        self.assertIn("step REM failed 3 times; the retry limit is reached", messages)
        self.assertIn("cleanup completed: GTL", messages)

    def test_garbled_identity_until_the_limit_ends_instrument_not_identified_after_cleanup(self):
        simulator = self.simulator("port-a")
        simulator.replies[b"*IDN?\n"] = b"\xfe\xffSEFELEC,DXS500,0001,V1.00" + CR + XON
        job = self.run_readiness()
        self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?", b"*IDN?", b"*IDN?", b"GTL"], simulator.messages())
        self.assertIn("cleanup completed: GTL", messages_of(job))

    def test_stray_bytes_that_do_not_stop_end_communication_lost_and_send_nothing_more(self):
        simulator = self.simulator("port-a")
        simulator.replies[b"REM\n"] = b""
        simulator.replies[b"*IDN?\n"] = b""

        def noise():
            # Bytes keep arriving: synchronization cannot be established again.
            while not stop.is_set():
                simulator.inject(b"\xff")
                stop.wait(0.02)

        stop = threading.Event()
        thread = threading.Thread(target=noise)
        thread.daemon = True
        thread.start()
        try:
            job = self.run_readiness()
        finally:
            stop.set()
            thread.join()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual([b"REM"], simulator.messages())
        self.assertTrue([m for m in messages_of(job) if m.startswith(
            "communication not synchronized again after step REM")])


class QuietPeriodTest(ServiceTestCase):
    command_timeout_s = 0.3
    quiet_period_s = 1.0

    def test_synchronization_waits_for_the_configured_quiet_period(self):
        self.simulator("port-a").replies[b"REM\n"] = [b"", XON]
        start = time.time()
        job = self.run_readiness()
        self.assertEqual(("completed", None), (job["state"], job["cause"]))
        # One timeout of the first REM, then one quiet period before the repetition.
        self.assertGreaterEqual(time.time() - start, 0.3 + 1.0)


class MeasurementRetryTests(AbortClient):
    """Scenarios for one measurement job type. A subclass supplies the test case and the replies."""

    command_timeout_s = 0.3

    def replies(self, **kwargs):
        raise NotImplementedError

    def expected_sequence(self):
        raise NotImplementedError

    def test_recovered_timeout_of_a_setting(self):
        replies = self.replies()
        replies[b"PAR 7\n"] = [b"", XON]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("completed", "pass"), (job["state"], job["result"]["verdict"]))
        expected = list(self.expected_sequence())
        expected.insert(expected.index(b"PAR 7"), b"PAR 7")
        self.assertEqual(expected, self.sent())
        self.assertIn("repeating step PAR 7: attempt 2 of 3", messages_of(job))

    def test_stray_bytes_before_the_register_check_are_logged_and_the_query_is_repeated(self):
        replies = self.replies()
        replies[b"*ESR?\n"] = [b"\xfe#H80\r\x11", b"#H80\r\x11"]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual("completed", job["state"])
        meas = self.sent().index(b"MEAS")
        self.assertEqual([b"*STB?", b"*ESR?", b"*ESR?", b"MEAS"], self.sent()[meas - 3:meas + 1])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_exhausted_limit_in_the_function_context_cleans_up_and_sends_no_meas(self):
        replies = self.replies()
        replies[b"PAR 7\n"] = b""
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual([b"PAR 7", b"PAR 7", b"PAR 7", b"QUIT", b"GTL"], self.sent()[-5:])
        self.assertNotIn(b"MEAS", self.sent())
        self.assertIn("cleanup completed: QUIT, GTL", messages_of(job))

    def test_exhausted_limit_before_configuration_cleans_up_with_gtl_only(self):
        replies = self.replies()
        replies[b"*STB?\n"] = b"#H0" + XON
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?", b"*STB?", b"*STB?", b"*STB?", b"GTL"], self.sent())

    def test_abort_during_a_retry_ends_aborted_after_cleanup(self):
        replies = self.replies()
        replies[b"PAR 7\n"] = b""
        job = self.abort_at(replies, b"PAR 7\n", self.start)
        self.assertEqual(("aborted", "aborted_by_client"), (job["state"], job["cause"]))
        self.assertEqual([b"PAR 7", b"QUIT", b"GTL"], self.sent()[-3:])
        self.assertEqual(1, self.sent().count(b"PAR 7"))
        self.assertNotIn(b"MEAS", self.sent())
        self.assertFalse([m for m in messages_of(job) if m.startswith("repeating step")])
        self.assertIn("cleanup completed: QUIT, GTL", messages_of(job))

    def test_lost_meas_acknowledgement_is_not_repeated(self):
        replies = self.replies()
        replies[b"MEAS\n"] = b""
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual(1, self.sent().count(b"MEAS"))
        self.assertEqual(b"MEAS", self.sent()[-1])
        self.assertFalse([m for m in messages_of(job) if m.startswith("repeating step")])

    def test_status_timeout_after_meas_is_not_repeated(self):
        replies = self.replies()
        replies[b"*STB?\n"] = [stb(IDLE), stb(IDLE), stb(RUNNING), b""]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        after_meas = self.sent()[self.sent().index(b"MEAS"):]
        self.assertEqual([b"MEAS", b"*STB?", b"*STB?"], after_meas)
        self.assertFalse([m for m in messages_of(job) if m.startswith("repeating step")])

    def test_lost_measurement_query_reply_is_not_repeated(self):
        replies = self.replies()
        replies[b"MEAS?\n"] = b""
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "communication_lost"), (job["state"], job["cause"]))
        self.assertEqual(1, self.sent().count(b"MEAS?"))
        self.assertEqual(b"MEAS?", self.sent()[-1])


class AcHipotRetryTest(MeasurementRetryTests, test_ac_hipot.AcHipotTestCase):
    def replies(self, **kwargs):
        return test_ac_hipot.hipot_replies(**kwargs)

    def expected_sequence(self):
        return test_ac_hipot.EXPECTED_SEQUENCE


class InsulationResistanceRetryTest(
        MeasurementRetryTests, test_insulation_resistance.InsulationResistanceTestCase):
    def replies(self, **kwargs):
        return test_insulation_resistance.insulation_replies(**kwargs)

    def expected_sequence(self):
        return test_insulation_resistance.EXPECTED_SEQUENCE
