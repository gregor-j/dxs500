# -*- coding: utf-8 -*-
from __future__ import print_function

from tests.harness import ServiceTestCase
from tests.simulator import default_replies

READINESS = {"instrument": "dxs500", "port": "port-a", "type": "readiness", "context": {}}


class PortJobsTest(ServiceTestCase):
    def _silence(self, port_id):
        """Make the instrument on the port ignore *IDN?, so that its job runs until the timeout."""
        replies = default_replies()
        del replies[b"*IDN?\n"]
        self.simulator(port_id).replies = replies

    def _start(self, port="port-a"):
        status, body = self.post("/api/v1/jobs", dict(READINESS, port=port))
        self.assertEqual(202, status)
        return body["job_id"]

    def _state(self, job_id):
        return self.get("/api/v1/jobs/" + job_id)[1]["state"]

    def test_busy_port_refuses_a_second_job_and_sends_nothing(self):
        self._silence("port-a")
        job_id = self._start()
        self.assertTrue(self.wait_until(lambda: self.simulator("port-a").messages()[-1:] == [b"*IDN?"]))
        sent = self.simulator("port-a").received
        self.assertEqual(409, self.post("/api/v1/jobs", READINESS)[0])
        self.assertEqual(sent, self.simulator("port-a").received)
        self.assertEqual("running", self._state(job_id))
        self.assertTrue(self.wait_until(lambda: self._state(job_id) == "failed", timeout=10))

    def test_jobs_on_two_ports_run_at_the_same_time(self):
        self._silence("port-a")
        job_a = self._start("port-a")
        self.assertTrue(self.wait_until(lambda: self.simulator("port-a").messages()[-1:] == [b"*IDN?"]))
        job_b = self.run_readiness("port-b")
        self.assertEqual("completed", job_b["state"])
        self.assertEqual("running", self._state(job_a))
        self.assertTrue(self.wait_until(lambda: self._state(job_a) == "failed", timeout=10))

    def test_last_result_stays_until_the_next_job_on_the_port_starts(self):
        first = self.run_readiness("port-a")
        other = self.run_readiness("port-b")
        status, again, _ = self.get("/api/v1/jobs/" + first["id"])
        self.assertEqual(200, status)
        self.assertEqual(first["result"], again["result"])
        self.assertEqual(first["lines"], again["lines"])
        second = self.run_readiness("port-a")
        self.assertEqual(404, self.get("/api/v1/jobs/" + first["id"])[0])
        self.assertEqual(200, self.get("/api/v1/jobs/" + second["id"])[0])
        # A job on port-a does not replace the last job of port-b.
        self.assertEqual(200, self.get("/api/v1/jobs/" + other["id"])[0])

    def test_job_ids_are_unknown_after_a_service_restart(self):
        job = self.run_readiness()
        self.service.stop()
        self.setUp()
        self.assertEqual(404, self.get("/api/v1/jobs/" + job["id"])[0])
