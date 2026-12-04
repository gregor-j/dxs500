# -*- coding: utf-8 -*-
from __future__ import print_function

from tests.harness import ServiceTestCase


class HealthTest(ServiceTestCase):
    def test_health_reports_version_and_unused_free_ports(self):
        status, body, content_type = self.get("/api/v1/health")
        self.assertEqual(200, status)
        self.assertEqual("application/json", content_type)
        self.assertTrue(body["version"])
        self.assertEqual(["port-a", "port-b"], sorted(body["ports"]))

    def test_forwarding_process_owns_port_after_start(self):
        _, body, _ = self.get("/api/v1/health")
        for port_id in ("port-a", "port-b"):
            self.assertEqual(
                {"owner": "forwarding_process", "job_id": None}, body["ports"][port_id]
            )
        self.assertEqual(
            [("start", "port-a", ["forward", "start", "port-a"])],
            self.controller.starts("port-a"),
        )

    def test_unknown_path_returns_json_404(self):
        status, body, content_type = self.get("/api/v1/jobs")
        self.assertEqual(404, status)
        self.assertEqual("application/json", content_type)
        self.assertEqual("not_found", body["error"])
