# -*- coding: utf-8 -*-
from __future__ import print_function

from tests.harness import ServiceTestCase
from tests.simulator import CR, XON, Dxs500Simulator, default_replies

READINESS = {"instrument": "dxs500", "port": "port-a", "type": "readiness", "context": {}}
RESERVED = ("job_id", "job_type", "port", "measure_instrument", "scope", "facility")


class ReadinessTest(ServiceTestCase):
    def test_successful_readiness_check(self):
        job = self.run_readiness()
        self.assertEqual("completed", job["state"])
        self.assertIsNone(job["cause"])
        self.assertEqual(
            {"manufacturer": "SEFELEC", "model": "DXS500", "serial_number": "0001", "firmware": "V1.00"},
            job["result"]["identity"],
        )
        self.assertEqual(job["result"]["identity"], job["instrument"])
        self.assertEqual(
            {"raw": 1, "interlock_closed": True, "instrument_error": False, "test_running": False,
             "pass_indication": False, "esr_summary": False, "stb_summary": False},
            job["result"]["status"],
        )
        self.assertEqual(
            [b"REM", b"*IDN?", b"*STB?", b"GTL"], self.simulator("port-a").messages()
        )

    def test_wrong_identity_fails_and_sends_no_configuration(self):
        simulator = self.simulator("port-a")
        simulator.replies = default_replies(identity=b"OTHER,MGR10,1,V2")
        job = self.run_readiness()
        self.assertEqual("failed", job["state"])
        self.assertEqual("instrument_not_identified", job["cause"])
        self.assertIsNone(job["result"])
        self.assertEqual([b"REM", b"*IDN?"], simulator.messages())
        self.assertIn("unknown instrument: local control not given back, nothing more is sent",
                      [line["message"] for line in job["lines"]])

    def test_unknown_port_and_instrument_return_404_and_send_nothing(self):
        for body in (dict(READINESS, port="nope"), dict(READINESS, instrument="mgr10")):
            status, _ = self.post("/api/v1/jobs", body)
            self.assertEqual(404, status)
        self.assertEqual([], self.opened)
        self.assertEqual([], [c for c in self.controller.calls if c[0] == "stop"])
        self.assertEqual(b"", self.simulator("port-a").received)

    def test_invalid_request_returns_400_and_sends_nothing(self):
        for body in (
            dict(READINESS, type="bogus"),
            dict(READINESS, type="ac_hipot"),
            dict(READINESS, context={"user": 5}),
            dict(READINESS, context={"job_id": "x"}),
            dict(READINESS, context=[]),
        ):
            status, response = self.post("/api/v1/jobs", body)
            self.assertEqual(400, status, body)
            self.assertTrue(response["errors"])
        self.assertEqual([], self.opened)

    def test_takeover_only_for_requested_port_and_first_job(self):
        self.run_readiness("port-a")
        self.run_readiness("port-a")
        stops = [c for c in self.controller.calls if c[0] == "stop"]
        self.assertEqual([("stop", "port-a", ["forward", "stop", "port-a"])], stops)
        self.assertEqual(1, len(self.opened))
        self.assertEqual("/dev/test-port-a", self.opened[0][0])
        _, health, _ = self.get("/api/v1/health")
        self.assertEqual("service", health["ports"]["port-a"]["owner"])
        self.assertEqual("forwarding_process", health["ports"]["port-b"]["owner"])
        # The supervision must not restart the forwarding process of a taken-over port.
        self.wait_until(lambda: False, timeout=0.3)
        self.assertEqual(1, len(self.controller.starts("port-a")))

    def test_status_cursor_returns_only_new_lines(self):
        job = self.run_readiness()
        lines = job["lines"]
        self.assertEqual(list(range(1, len(lines) + 1)), [l["seq"] for l in lines])
        for line in lines:
            self.assertEqual({"seq", "timestamp", "level", "message"}, set(line))
            self.assertIn(line["level"], ("info", "warning", "error"))
        _, later, _ = self.get("/api/v1/jobs/%s?after=3" % job["id"])
        self.assertEqual(lines[3:], later["lines"])
        _, none, _ = self.get("/api/v1/jobs/%s?after=%d" % (job["id"], len(lines)))
        self.assertEqual([], none["lines"])
        self.assertEqual(400, self.get("/api/v1/jobs/%s?after=x" % job["id"])[0])

    def test_unknown_job_returns_404(self):
        self.assertEqual(404, self.get("/api/v1/jobs/unknown")[0])

    def test_protocol_logs_every_byte_with_control_characters_escaped(self):
        messages = [l["message"] for l in self.run_readiness()["lines"]]
        self.assertIn("tx: REM\\n", messages)
        self.assertIn("rx: \\x11", messages)
        self.assertIn("rx: SEFELEC,DXS500,0001,V1.00\\r", messages)

    def test_gelf_messages_carry_job_fields_and_context(self):
        context = {"flavor": "etp", "user": "operator", "record": "42"}
        job = self.run_readiness(context=context)
        self.assertIsNotNone(self.gelf.wait_for("job ended: state completed, cause None"))
        tx = self.gelf.wait_for("tx: REM\\n")
        self.assertEqual("tx", tx["_direction"])
        job_messages = [m for m in self.gelf.messages if m.get("_job_id") == job["id"]]
        self.assertGreaterEqual(len(job_messages), len(job["lines"]))
        for message in job_messages:
            self.assertEqual("test-facility", message["_facility"])
            self.assertEqual("measure_instruments", message["_scope"])
            self.assertEqual("DXS500", message["_measure_instrument"])
            self.assertEqual("readiness", message["_job_type"])
            self.assertEqual("port-a", message["_port"])
            self.assertTrue(message["_service_version"])
            self.assertTrue(message["host"])
            for name, value in context.items():
                self.assertEqual(value, message["_" + name])

    def test_event_before_reply_is_distinct_evidence(self):
        simulator = self.simulator("port-a")
        simulator.replies[b"*IDN?\n"] = b"Z" + b"SEFELEC,DXS500,0001,V1.00" + CR + XON
        job = self.run_readiness()
        self.assertEqual("completed", job["state"])
        self.assertIn("rx: Z", [l["message"] for l in job["lines"]])

    def test_silent_instrument_ends_communication_lost_and_second_job_gets_409(self):
        simulator = self.simulator("port-a")
        replies = default_replies()
        del replies[b"*IDN?\n"]
        simulator.replies = replies
        status, body = self.post("/api/v1/jobs", READINESS)
        self.assertEqual(202, status)
        job_id = body["job_id"]
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/health")[1]["ports"]["port-a"]["job_id"] == job_id))
        self.assertEqual(409, self.post("/api/v1/jobs", READINESS)[0])
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/jobs/" + job_id)[1]["state"] == "failed", timeout=10))
        job = self.get("/api/v1/jobs/" + job_id)[1]
        self.assertEqual("communication_lost", job["cause"])
        # The step is repeated up to max_retries (2) times, then the cleanup runs.
        self.assertEqual([b"REM", b"*IDN?", b"*IDN?", b"*IDN?", b"GTL"], simulator.messages())
        self.assertIsNone(self.get("/api/v1/health")[1]["ports"]["port-a"]["job_id"])

    def test_unopenable_port_fails_with_port_unavailable(self):
        def broken(device, line):
            raise IOError("busy")

        self.service._ports._serial_factory = broken
        job = self.run_readiness()
        self.assertEqual("port_unavailable", job["cause"])
