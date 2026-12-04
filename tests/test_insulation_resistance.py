# -*- coding: utf-8 -*-
from __future__ import print_function

from tests.harness import ServiceTestCase
from tests.simulator import CR, XON, default_replies
from tests.test_ac_hipot import ENDED_FAIL, ENDED_PASS, IDLE, RUNNING, stb

PARAMETERS = {
    "parameter_set": 7,
    "voltage_v": 500,
    "lower_resistance_limit_ohm": 1e6,
    "upper_resistance_limit_ohm": 1e9,
    "rise_time_s": 2,
    "hold_time_s": 3,
    "fall_time_s": 2,
    "filter_mode": "NOR",
}

# The commands that the service must send, in order, for PARAMETERS.
EXPECTED_SEQUENCE = [
    b"REM", b"*IDN?", b"*STB?", b"SRQ",
    b"CONF", b"FILT NOR", b"QUIT",
    b"MEG", b"PAR 7", b"DCV 500",
    b"CBHLIM 1.000E+09", b"HLIM 1.000E+09", b"LLIM 1.000E+06",
    b"RTIM 2", b"HTIM 3", b"FTIM 2",
    b"*STB?", b"*ESR?", b"MEAS",
    b"*STB?", b"*STB?", b"*ESR?", b"MEAS?", b"*STB?",
    b"STOP", b"QUIT", b"GTL",
]


def insulation_replies(stb_sequence=(IDLE, IDLE, RUNNING, ENDED_PASS), esr=0x80,
                       measurement=b"OHM 2.500E+08"):
    """Return the replies of an instrument that runs one insulation-resistance measurement."""
    replies = default_replies()
    for command in EXPECTED_SEQUENCE + [b"HLIM 2.000E+11", b"CBHLIM 2.000E+11"]:
        replies.setdefault(command + b"\n", XON)
    replies[b"*STB?\n"] = [stb(value) for value in stb_sequence]
    replies[b"*ESR?\n"] = b"#H%02X" % esr + CR + XON
    replies[b"MEAS?\n"] = measurement + CR + XON
    return replies


class InsulationResistanceTestCase(ServiceTestCase):
    def start(self, parameters=None, **changes):
        """Post an `insulation_resistance` job. Return (HTTP status, body)."""
        body = dict(PARAMETERS if parameters is None else parameters)
        body.update(changes)
        return self.post("/api/v1/jobs", {
            "instrument": "dxs500", "port": "port-a", "type": "insulation_resistance",
            "parameters": body, "context": {"user": "tester"},
        })

    def run_job(self, **changes):
        status, body = self.start(**changes)
        self.assertEqual(202, status, body)
        job_id = body["job_id"]
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/jobs/" + job_id)[1]["state"] != "running"))
        return self.get("/api/v1/jobs/" + job_id)[1]

    def sent(self):
        return self.simulator("port-a").messages()


class InsulationResistanceWorkflowTest(InsulationResistanceTestCase):
    def test_pass_returns_resistance_verdict_and_exact_command_sequence(self):
        self.simulator("port-a").replies = insulation_replies()
        job = self.run_job()
        self.assertEqual("completed", job["state"])
        self.assertIsNone(job["cause"])
        self.assertEqual({"resistance_ohm": 2.5e8, "verdict": "pass"}, job["result"])
        self.assertEqual("DXS500", job["instrument"]["model"])
        self.assertEqual(EXPECTED_SEQUENCE, self.sent())

    def test_failed_specimen_is_a_completed_job_with_value(self):
        self.simulator("port-a").replies = insulation_replies(
            stb_sequence=(IDLE, IDLE, RUNNING, ENDED_FAIL), measurement=b"OHM 4.000E+05")
        job = self.run_job()
        self.assertEqual("completed", job["state"])
        self.assertEqual({"resistance_ohm": 4e5, "verdict": "fail"}, job["result"])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_disabled_upper_limit_sends_the_maximum_threshold(self):
        self.simulator("port-a").replies = insulation_replies()
        job = self.run_job(upper_resistance_limit_ohm="disabled")
        self.assertEqual("completed", job["state"])
        self.assertEqual("disabled", job["parameters"]["upper_resistance_limit_ohm"])
        sent = self.sent()
        self.assertIn(b"HLIM 2.000E+11", sent)
        self.assertLess(sent.index(b"CBHLIM 2.000E+11"), sent.index(b"LLIM 1.000E+06"))

    def test_running_test_at_start_is_stopped_and_not_started_again(self):
        self.simulator("port-a").replies = insulation_replies(stb_sequence=(RUNNING,))
        job = self.run_job()
        self.assertEqual("test_running_at_start", job["cause"])
        self.assertEqual([b"REM", b"*IDN?", b"*STB?", b"STOP", b"QUIT", b"GTL"], self.sent())

    def test_same_family_instrument_gets_local_control_back_and_no_configuration(self):
        replies = insulation_replies()
        replies[b"*IDN?\n"] = b"SEFELEC,SXS16,0001,V1.00" + CR + XON
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?", b"GTL"], self.sent())
        messages = [line["message"] for line in job["lines"]]
        self.assertIn("same-family instrument: giving local control back with GTL", messages)
        self.assertIn("cleanup completed: GTL", messages)

    def test_unknown_instrument_gets_nothing_more(self):
        replies = insulation_replies()
        replies[b"*IDN?\n"] = b"ACME,PSU100,1,V2" + CR + XON
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?"], self.sent())
        self.assertIn("unknown instrument: local control not given back, nothing more is sent",
                      [line["message"] for line in job["lines"]])

    def test_malformed_measurement_is_state_unclear(self):
        self.simulator("port-a").replies = insulation_replies(measurement=b"garbage")
        job = self.run_job()
        self.assertEqual("state_unclear", job["cause"])
        self.assertIsNone(job["result"])


class InsulationResistanceValidationTest(InsulationResistanceTestCase):
    def assert_rejected(self, expected_field, expected_cause=None, **changes):
        status, body = self.start(**changes)
        self.assertEqual(400, status, body)
        fields = [error["field"] for error in body["errors"]]
        self.assertIn("parameters." + expected_field, fields, body)
        if expected_cause is not None:
            self.assertEqual(
                [expected_cause],
                [e.get("cause") for e in body["errors"] if e["field"] == "parameters." + expected_field])
        self.assertEqual(b"", self.simulator("port-a").received)
        self.assertEqual([], self.opened)
        return body

    def test_every_required_parameter_is_required(self):
        for name in PARAMETERS:
            parameters = dict(PARAMETERS)
            del parameters[name]
            status, body = self.start(parameters=parameters)
            self.assertEqual(400, status, name)
            self.assertIn({"field": "parameters." + name, "message": "is required"}, body["errors"])
        self.assertEqual(b"", self.simulator("port-a").received)

    def test_out_of_range_values(self):
        self.assert_rejected("parameter_set", parameter_set=10)
        self.assert_rejected("voltage_v", voltage_v=501)
        self.assert_rejected("voltage_v", voltage_v=9)
        self.assert_rejected("voltage_v", voltage_v=100.5)
        self.assert_rejected("lower_resistance_limit_ohm", lower_resistance_limit_ohm=3e11)
        self.assert_rejected("upper_resistance_limit_ohm", upper_resistance_limit_ohm=2e11)
        self.assert_rejected("rise_time_s", rise_time_s=1000)
        self.assert_rejected("fall_time_s", fall_time_s=-1)
        self.assert_rejected("filter_mode", filter_mode="RHT")

    def test_wrong_types_and_unknown_parameters(self):
        self.assert_rejected("voltage_v", voltage_v="500")
        self.assert_rejected("upper_resistance_limit_ohm", upper_resistance_limit_ohm=True)
        self.assert_rejected("hold_time", hold_time=5)

    def test_ordering_violation_upper_limit_not_above_lower(self):
        self.assert_rejected("upper_resistance_limit_ohm", upper_resistance_limit_ohm=1e6)
        self.assert_rejected("upper_resistance_limit_ohm", upper_resistance_limit_ohm=5e5)

    def test_continuous_hold_is_rejected(self):
        self.assert_rejected("hold_time_s", hold_time_s=0)

    def test_filter_cap_needs_a_lower_limit_within_its_range(self):
        self.assert_rejected("lower_resistance_limit_ohm", filter_mode="CAP", lower_resistance_limit_ohm=2e5)

    def test_blocked_settings_return_the_dedicated_cause(self):
        self.assert_rejected("lower_resistance_limit_ohm", "unverified_setting", lower_resistance_limit_ohm=0)
        self.assert_rejected("lower_resistance_limit_ohm", "unverified_setting", lower_resistance_limit_ohm=1e4)
        self.assert_rejected("rise_time_s", "unverified_setting", rise_time_s=0.5)
        self.assert_rejected("fall_time_s", "unverified_setting", fall_time_s=2.5)
        self.assert_rejected("hold_time_s", "unverified_setting", hold_time_s=1.5)
