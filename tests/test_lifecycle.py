# -*- coding: utf-8 -*-
from __future__ import print_function

import json
import os
import socket
import tempfile
import shutil
import StringIO
import unittest

from dxs500service import __version__, service
from tests.harness import FakeController, GelfReceiver, ServiceTestCase, make_config


class GelfEventTest(ServiceTestCase):
    def assert_gelf_context(self, message):
        self.assertEqual("1.1", message["version"])
        self.assertEqual("test-facility", message["_facility"])
        self.assertEqual("measure_instruments", message["_scope"])
        self.assertEqual(__version__, message["_service_version"])
        self.assertEqual(socket.gethostname(), message["host"])
        self.assertIsInstance(message["timestamp"], float)

    def test_start_event_carries_context_fields(self):
        message = self.gelf.wait_for("service start")
        self.assertIsNotNone(message)
        self.assert_gelf_context(message)
        self.assertEqual(6, message["level"])

    def test_stop_event_is_sent_on_stop(self):
        self.service.stop()
        message = self.gelf.wait_for("service stop")
        self.assertIsNotNone(message)
        self.assert_gelf_context(message)

    def test_first_start_stops_nothing_first(self):
        self.assertEqual("start", self.controller.calls[0][0])

    def test_no_restart_event_at_first_start(self):
        self.gelf.wait_for("service start")
        self.assertIsNone(self.gelf.wait_for("service restart", timeout=0.2))


class RestartEventTest(ServiceTestCase):
    restart_count = 2

    def test_restart_event_names_restart_count(self):
        message = self.gelf.wait_for("service restart")
        self.assertIsNotNone(message)
        self.assertEqual("test-facility", message["_facility"])
        self.assertEqual("measure_instruments", message["_scope"])
        self.assertEqual(2, message["_restart_count"])

    def test_stale_forwarding_process_is_stopped_before_start(self):
        for port_id in ("port-a", "port-b"):
            first = [c[0] for c in self.controller.calls if c[1] == port_id][:2]
            self.assertEqual(["stop", "start"], first)

    def test_nothing_is_started_on_instruments_but_forwarding_runs(self):
        _, body, _ = self.get("/api/v1/health")
        self.assertEqual("forwarding_process", body["ports"]["port-a"]["owner"])
        self.assertIsNone(body["ports"]["port-a"]["job_id"])


class SupervisionTest(ServiceTestCase):
    def test_dead_forwarding_process_is_restarted_and_logged(self):
        self.controller.die("port-a")
        self.assertTrue(self.wait_until(lambda: len(self.controller.starts("port-a")) == 2))
        self.assertIsNotNone(self.gelf.wait_for("forwarding process died"))
        self.assertTrue(self.wait_until(
            lambda: self.get("/api/v1/health")[1]["ports"]["port-a"]["owner"] == "forwarding_process"))
        self.assertEqual(1, len(self.controller.starts("port-b")))

    def test_forwarding_processes_are_stopped_with_the_service(self):
        self.service.stop()
        stops = sorted(c[1] for c in self.controller.calls if c[0] == "stop")
        self.assertEqual(["port-a", "port-b"], stops)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.gelf = GelfReceiver()
        self.dir = tempfile.mkdtemp(dir=os.getcwd())
        self.stderr = StringIO.StringIO()

    def tearDown(self):
        self.gelf.close()
        shutil.rmtree(self.dir)

    def write_config(self, config):
        path = os.path.join(self.dir, "config.json")
        with open(path, "w") as config_file:
            json.dump(config, config_file)
        return path

    def run_main(self, path):
        return service.main([path], controller=FakeController(), stderr=self.stderr)

    def test_missing_configuration_stops_start_up_with_clear_error(self):
        self.assertEqual(2, self.run_main(os.path.join(self.dir, "absent.json")))
        self.assertIn("cannot read configuration file", self.stderr.getvalue())

    def test_missing_argument_stops_start_up(self):
        self.assertEqual(2, service.main([], stderr=self.stderr))
        self.assertIn("usage", self.stderr.getvalue())

    def test_invalid_json_stops_start_up(self):
        path = os.path.join(self.dir, "bad.json")
        with open(path, "w") as config_file:
            config_file.write("{")
        self.assertEqual(2, self.run_main(path))
        self.assertIn("not valid JSON", self.stderr.getvalue())

    def test_invalid_values_are_named_in_error_and_sent_to_gelf(self):
        config = make_config(self.gelf.port)
        config["ports"]["port-a"]["line"]["parity"] = "X"
        config["limits"]["max_retries"] = -1
        self.assertEqual(2, self.run_main(self.write_config(config)))
        self.assertIn("ports.port-a.line.parity", self.stderr.getvalue())
        message = self.gelf.wait_for("configuration error")
        self.assertIsNotNone(message)
        self.assertEqual(3, message["level"])
        self.assertIn("ports.port-a.line.parity", message["full_message"])

    def test_each_invalid_setting_is_rejected(self):
        def mutate(change):
            config = make_config(self.gelf.port)
            change(config)
            return config
        bad = [
            lambda c: c.pop("ports"),
            lambda c: c.update(ports={}),
            lambda c: c["http"].update(port=70000),
            lambda c: c["http"].update(port="80"),
            lambda c: c["gelf"].pop("facility"),
            lambda c: c["gelf"].update(host=""),
            lambda c: c["limits"].update(command_timeout_s=0),
            lambda c: c["limits"].update(unknown=1),
            lambda c: c["ports"]["port-a"]["forwarding"].update(start=[]),
            lambda c: c["ports"]["port-a"]["forwarding"].update(stop="kill"),
            lambda c: c["ports"]["port-a"]["line"].update(baudrate=True),
            lambda c: c["ports"]["port-a"].pop("device"),
            lambda c: c.update(ports={"bad id": c["ports"]["port-a"]}),
        ]
        path = None
        for index, change in enumerate(bad):
            path = self.write_config(mutate(change))
            self.assertEqual(2, self.run_main(path), "case %d accepted" % index)

    def test_crash_is_logged_and_exit_code_is_non_zero(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        config = make_config(self.gelf.port)
        config["http"]["port"] = blocker.getsockname()[1]
        try:
            code = self.run_main(self.write_config(config))
        finally:
            blocker.close()
        self.assertEqual(1, code)
        message = self.gelf.wait_for("service crash")
        self.assertIsNotNone(message)
        self.assertEqual(3, message["level"])
        self.assertEqual("test-facility", message["_facility"])
        self.assertIn("Traceback", message["full_message"])

    def test_example_configuration_is_valid(self):
        from dxs500service import config
        example = os.path.join(os.path.dirname(__file__), "..", "config.example.json")
        config.load_config(example)
