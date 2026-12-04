# -*- coding: utf-8 -*-
from __future__ import print_function

from tests.harness import ServiceTestCase
from tests.simulator import CR, XON, default_replies

PARAMETERS = {
    "parameter_set": 7,
    "voltage_v": 1500,
    "upper_current_limit_a": 0.005,
    "lower_current_limit_a": 0.0005,
    "detection_mode": "I",
    "timing_mode": "AUT",
    "rise_time_s": 2,
    "hold_time_s": 3,
    "fall_time_s": 2,
    "filter_mode": "NOR",
    "power_mode_m335": False,
    "ramp_detection_mode": "OFF",
    "ramp_voltage_display": True,
    "ramp_current_display": True,
}

# The commands that the service must send, in order, for PARAMETERS.
EXPECTED_SEQUENCE = [
    b"REM", b"*IDN?", b"*STB?", b"SRQ",
    b"CONF", b"FILT NOR", b"EXP ON", b"M335 OFF", b"QUIT",
    b"HIP", b"PAR 7", b"ACV 1500",
    b"CBHLIM 5.000E-03", b"HLIM 5.000E-03", b"LLIM 5.000E-04",
    b"DET I", b"TIM AUT", b"RTIM 2", b"HTIM 3", b"FTIM 2",
    b"RDET OFF", b"UDISP ON", b"IDISP ON",
    b"*STB?", b"*ESR?", b"MEAS",
    b"*STB?", b"*STB?", b"*ESR?", b"MEAS?", b"*STB?",
    b"STOP", b"QUIT", b"GTL",
]


def stb(value):
    return b"#H%02X" % value + CR + XON


# STB values: bit 0 interlock closed, bit 1 error, bit 2 running, bit 3 pass.
IDLE, RUNNING, ENDED_PASS, ENDED_FAIL = 0x01, 0x05, 0x09, 0x01


def hipot_replies(stb_sequence=(IDLE, IDLE, RUNNING, ENDED_PASS), esr=0x80,
                  measurement=b"VOLT 1.502E+03 AMP 1.100E-03"):
    """Return the replies of an instrument that runs one AC Hipot test.

    `stb_sequence` lists the successive `*STB?` replies: the identification read,
    the read before `MEAS`, and the reads while the test runs. The last repeats.
    """
    replies = default_replies()
    for command in EXPECTED_SEQUENCE + [b"LLIM 0.000E+00"]:
        replies.setdefault(command + b"\n", XON)
    replies[b"*STB?\n"] = [stb(value) for value in stb_sequence]
    replies[b"*ESR?\n"] = b"#H%02X" % esr + CR + XON
    replies[b"MEAS?\n"] = measurement + CR + XON
    return replies


class AcHipotTestCase(ServiceTestCase):
    def start(self, parameters=None, **changes):
        """Post an `ac_hipot` job. Return (HTTP status, body)."""
        body = dict(PARAMETERS if parameters is None else parameters)
        body.update(changes)
        return self.post("/api/v1/jobs", {
            "instrument": "dxs500", "port": "port-a", "type": "ac_hipot",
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


class AcHipotWorkflowTest(AcHipotTestCase):
    def test_pass_returns_values_verdict_and_effective_parameters(self):
        self.simulator("port-a").replies = hipot_replies()
        job = self.run_job()
        self.assertEqual("completed", job["state"])
        self.assertIsNone(job["cause"])
        self.assertEqual(
            {"voltage_v": 1502.0, "current_a": 0.0011, "verdict": "pass"}, job["result"])
        self.assertEqual("DXS500", job["instrument"]["model"])
        effective = dict(PARAMETERS, upper_current_limit_a=0.005, lower_current_limit_a=0.0005)
        self.assertEqual(effective, job["parameters"])
        self.assertEqual(EXPECTED_SEQUENCE, self.sent())

    def test_failed_specimen_is_a_completed_job_with_values(self):
        self.simulator("port-a").replies = hipot_replies(
            stb_sequence=(IDLE, IDLE, RUNNING, ENDED_FAIL),
            measurement=b"VOLT 9.000E+02 AMP 6.000E-03")
        job = self.run_job()
        self.assertEqual("completed", job["state"])
        self.assertEqual(
            {"voltage_v": 900.0, "current_a": 0.006, "verdict": "fail"}, job["result"])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_disabled_lower_limit_sends_zero(self):
        self.simulator("port-a").replies = hipot_replies()
        job = self.run_job(lower_current_limit_a="disabled")
        self.assertEqual("completed", job["state"])
        self.assertEqual("disabled", job["parameters"]["lower_current_limit_a"])
        self.assertIn(b"LLIM 0.000E+00", self.sent())
        self.assertLess(self.sent().index(b"CBHLIM 5.000E-03"), self.sent().index(b"LLIM 0.000E+00"))

    def test_protocol_records_that_the_frequency_was_not_set_or_checked(self):
        self.simulator("port-a").replies = hipot_replies()
        job = self.run_job()
        self.assertTrue([line for line in job["lines"] if "mains frequency" in line["message"]
                         and "not set or checked" in line["message"]])

    def test_event_z_ends_a_test_that_was_never_seen_running(self):
        replies = hipot_replies(stb_sequence=(IDLE, IDLE, ENDED_PASS))
        replies[b"MEAS\n"] = XON + b"Z"
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual("completed", job["state"])
        self.assertEqual("pass", job["result"]["verdict"])

    def test_test_never_seen_running_without_event_is_state_unclear(self):
        self.simulator("port-a").replies = hipot_replies(stb_sequence=(IDLE,))
        job = self.run_job()
        self.assertEqual("failed", job["state"])
        self.assertEqual("state_unclear", job["cause"])
        self.assertEqual(1, self.sent().count(b"MEAS"))
        self.assertEqual([b"STOP", b"QUIT", b"GTL"], self.sent()[-3:])

    def test_wrong_identity_sends_no_configuration(self):
        self.simulator("port-a").replies = default_replies(identity=b"OTHER,MGR10,1,V2")
        job = self.run_job()
        self.assertEqual("instrument_not_identified", job["cause"])
        self.assertEqual([b"REM", b"*IDN?"], self.sent())
        self.assertIn("unknown instrument: local control not given back, nothing more is sent",
                      [line["message"] for line in job["lines"]])

    def test_same_family_instrument_gets_local_control_back_and_no_configuration(self):
        replies = hipot_replies()
        replies[b"*IDN?\n"] = b"SEFELEC,SXS16,0001,V1.00" + CR + XON
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual(("failed", "instrument_not_identified"), (job["state"], job["cause"]))
        self.assertEqual([b"REM", b"*IDN?", b"GTL"], self.sent())
        messages = [line["message"] for line in job["lines"]]
        self.assertIn("same-family instrument: giving local control back with GTL", messages)
        self.assertIn("cleanup completed: GTL", messages)

    def test_running_test_at_start_is_stopped_and_not_started_again(self):
        self.simulator("port-a").replies = hipot_replies(stb_sequence=(RUNNING,))
        job = self.run_job()
        self.assertEqual("failed", job["state"])
        self.assertEqual("test_running_at_start", job["cause"])
        self.assertEqual([b"REM", b"*IDN?", b"*STB?", b"STOP", b"QUIT", b"GTL"], self.sent())

    def test_open_interlock_before_meas_sends_no_meas(self):
        self.simulator("port-a").replies = hipot_replies(stb_sequence=(IDLE, 0x00))
        job = self.run_job()
        self.assertEqual("interlock_open", job["cause"])
        self.assertNotIn(b"MEAS", self.sent())
        self.assertEqual([b"QUIT", b"GTL"], self.sent()[-2:])

    def test_instrument_error_before_meas_sends_no_meas(self):
        self.simulator("port-a").replies = hipot_replies(stb_sequence=(IDLE, 0x03))
        job = self.run_job()
        self.assertEqual("instrument_error", job["cause"])
        self.assertNotIn(b"MEAS", self.sent())

    def test_dialog_error_before_meas_sends_no_meas(self):
        self.simulator("port-a").replies = hipot_replies(esr=0x10)
        job = self.run_job()
        self.assertEqual("dialog_error", job["cause"])
        self.assertNotIn(b"MEAS", self.sent())

    def test_interlock_opening_during_the_test_stops_it(self):
        self.simulator("port-a").replies = hipot_replies(stb_sequence=(IDLE, IDLE, RUNNING, 0x04))
        job = self.run_job()
        self.assertEqual("interlock_open", job["cause"])
        self.assertEqual([b"STOP", b"QUIT", b"GTL"], self.sent()[-3:])
        self.assertEqual(1, self.sent().count(b"MEAS"))

    def test_instrument_error_during_the_test_is_not_a_verdict(self):
        self.simulator("port-a").replies = hipot_replies(stb_sequence=(IDLE, IDLE, RUNNING, 0x03))
        job = self.run_job()
        self.assertEqual("instrument_error", job["cause"])
        self.assertIsNone(job["result"])

    def test_lost_communication_after_meas_sends_nothing_more_and_never_repeats_meas(self):
        replies = hipot_replies()
        replies[b"*STB?\n"] = [stb(IDLE), stb(IDLE), stb(RUNNING), b""]
        self.simulator("port-a").replies = replies
        job = self.run_job()
        self.assertEqual("failed", job["state"])
        self.assertEqual("communication_lost", job["cause"])
        self.assertEqual(1, self.sent().count(b"MEAS"))
        self.assertEqual(b"*STB?", self.sent()[-1])

    def test_malformed_measurement_is_state_unclear(self):
        self.simulator("port-a").replies = hipot_replies(measurement=b"garbage")
        job = self.run_job()
        self.assertEqual("state_unclear", job["cause"])
        self.assertIsNone(job["result"])
        self.assertEqual([b"STOP", b"QUIT", b"GTL"], self.sent()[-3:])


class AcHipotValidationTest(AcHipotTestCase):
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

    def test_missing_parameters_object_returns_400(self):
        status, body = self.post("/api/v1/jobs", {
            "instrument": "dxs500", "port": "port-a", "type": "ac_hipot"})
        self.assertEqual(400, status)
        self.assertEqual("parameters", body["errors"][0]["field"])

    def test_all_errors_are_listed_together(self):
        body = self.assert_rejected("voltage_v", voltage_v=9000, hold_time_s=0, filter_mode="X")
        self.assertGreaterEqual(len(body["errors"]), 3)

    def test_out_of_range_values(self):
        self.assert_rejected("parameter_set", parameter_set=10)
        self.assert_rejected("voltage_v", voltage_v=5001)
        self.assert_rejected("voltage_v", voltage_v=5)
        self.assert_rejected("voltage_v", voltage_v=1500.5)
        self.assert_rejected("upper_current_limit_a", upper_current_limit_a=0.2)
        self.assert_rejected("upper_current_limit_a", upper_current_limit_a=0.00001)
        self.assert_rejected("upper_current_limit_a", upper_current_limit_a=0.00555)
        self.assert_rejected("lower_current_limit_a", lower_current_limit_a=-0.001)
        self.assert_rejected("rise_time_s", rise_time_s=1000)
        self.assert_rejected("hold_time_s", hold_time_s=0)
        self.assert_rejected("fall_time_s", fall_time_s=-1)
        self.assert_rejected("filter_mode", filter_mode="XYZ")
        self.assert_rejected("power_mode_m335", power_mode_m335="yes")

    def test_wrong_types(self):
        self.assert_rejected("voltage_v", voltage_v="1500")
        self.assert_rejected("upper_current_limit_a", upper_current_limit_a=True)
        self.assert_rejected("detection_mode", detection_mode=3)

    def test_ordering_violation_lower_limit_not_below_upper(self):
        self.assert_rejected("lower_current_limit_a", lower_current_limit_a=0.005)
        self.assert_rejected("lower_current_limit_a", lower_current_limit_a=0.006)

    def test_detection_off_and_untimed_mode_are_rejected(self):
        self.assert_rejected("detection_mode", detection_mode="OFF")
        self.assert_rejected("timing_mode", timing_mode="FAIL")

    def test_unknown_parameter_is_rejected(self):
        self.assert_rejected("hold_time", hold_time=5)

    def test_software_ramp_detection_needs_current_display_and_long_ramps(self):
        self.assert_rejected("ramp_current_display", ramp_detection_mode="I", ramp_current_display=False)
        self.assert_rejected("rise_time_s", ramp_detection_mode="I", rise_time_s=1)
        self.assert_rejected("fall_time_s", ramp_detection_mode="I+DELTA", fall_time_s=1)

    def test_blocked_settings_return_the_dedicated_cause(self):
        self.assert_rejected("voltage_v", "unverified_setting", voltage_v=50)
        self.assert_rejected("upper_current_limit_a", "unverified_setting", upper_current_limit_a=0.1,
                             lower_current_limit_a="disabled")
        self.assert_rejected("rise_time_s", "unverified_setting", rise_time_s=0.5)
        self.assert_rejected("fall_time_s", "unverified_setting", fall_time_s=2.5)
        self.assert_rejected("lower_current_limit_a", "unverified_setting", lower_current_limit_a=0.00055)

    def test_delta_detection_is_blocked_by_the_unverified_threshold_scaling(self):
        self.assert_rejected("delta_current_threshold_a", "unverified_setting",
                             detection_mode="DELTA", delta_current_threshold_a=0.02)
        self.assert_rejected("delta_current_threshold_a", detection_mode="I+DELTA")
        self.assert_rejected("delta_current_threshold_a", delta_current_threshold_a=0.02)

    def test_ramp_thresholds_are_blocked_by_the_unverified_scaling(self):
        self.assert_rejected("ramp_current_limit_a", "unverified_setting",
                             ramp_detection_mode="FI", ramp_current_limit_a=0.01)
        self.assert_rejected("ramp_delta_current_threshold_a", "unverified_setting",
                             ramp_detection_mode="DELTA", ramp_delta_current_threshold_a=0.01)
        self.assert_rejected("ramp_current_limit_a", ramp_detection_mode="OFF", ramp_current_limit_a=0.01)
