# -*- coding: utf-8 -*-
"""Failed identification: same-family instrument versus unknown instrument."""
from __future__ import print_function

from tests.harness import ServiceTestCase
from tests.simulator import default_replies

SAME_FAMILY = b"SEFELEC,SXS16,0001,V1.00"
UNKNOWN = b"ACME,PSU100,1,V2"

GIVEN_BACK = "same-family instrument: giving local control back with GTL"
NOT_GIVEN_BACK = "unknown instrument: local control not given back, nothing more is sent"
GTL_COMPLETED = "cleanup completed: GTL"
GTL_NOT_CONFIRMED = "return to local control not confirmed"


def messages_of(job):
    return [line["message"] for line in job["lines"]]


class ReadinessIdentificationTest(ServiceTestCase):
    command_timeout_s = 0.3

    def run_with_identity(self, identity):
        simulator = self.simulator("port-a")
        simulator.replies = default_replies(identity=identity)
        return simulator, self.run_readiness()

    def test_same_family_instrument_gets_local_control_back(self):
        simulator, job = self.run_with_identity(SAME_FAMILY)
        self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
        self.assertIsNone(job["result"])
        self.assertEqual([b"REM", b"*IDN?", b"GTL"], simulator.messages())
        messages = messages_of(job)
        self.assertIn(GIVEN_BACK, messages)
        self.assertIn(GTL_COMPLETED, messages)

    def test_unknown_instruments_get_nothing_more(self):
        for identity in (UNKNOWN, b"OTHER,MGR10,1,V2"):
            simulator, job = self.run_with_identity(identity)
            self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
            self.assertEqual([b"REM", b"*IDN?"], simulator.messages())
            self.assertIn(NOT_GIVEN_BACK, messages_of(job))
            simulator.received = b""

    def test_unacknowledged_gtl_is_not_repeated_and_keeps_the_cause(self):
        simulator = self.simulator("port-a")
        simulator.replies = default_replies(identity=SAME_FAMILY)
        del simulator.replies[b"GTL\n"]
        job = self.run_readiness()
        self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?", b"GTL"], simulator.messages())
        messages = messages_of(job)
        self.assertTrue([m for m in messages if m.startswith("cleanup step GTL failed (no_response)")])
        self.assertIn(GTL_NOT_CONFIRMED, messages)

    def test_family_rule_ignores_case_and_surrounding_whitespace(self):
        simulator, job = self.run_with_identity(b" Sefelec S.A. , sxs16 ,0001,V1.00")
        self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?", b"GTL"], simulator.messages())
        self.assertIn(GIVEN_BACK, messages_of(job))

    def test_boundary_replies_are_unknown_instruments(self):
        for identity in (
                b"SEFELEC,MGR10,0001,V1.00",      # SEFELEC, but not an XS model
                b"ACME,SXS16,0001,V1.00",         # XS model of another manufacturer
                b"SEFELEC,SXS16,0001",            # three fields
                b"SEFELEC,SXS16,0001,V1.00,X",    # five fields
                b"SEFELEC,16SXS,0001,V1.00"):     # XS is not at the start of the model
            simulator, job = self.run_with_identity(identity)
            self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]),
                             identity)
            self.assertEqual([b"REM", b"*IDN?"], simulator.messages(), identity)
            self.assertIn(NOT_GIVEN_BACK, messages_of(job))
            simulator.received = b""
