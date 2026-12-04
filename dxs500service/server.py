# -*- coding: utf-8 -*-
"""HTTP server of the service (API version 1)."""
from __future__ import print_function

import json
import re
import threading
import urlparse
from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer
from SocketServer import ThreadingMixIn

from dxs500service import __version__, jobs as job_module

_JOB_PATH = re.compile(r"^/api/v1/jobs/([0-9a-zA-Z_-]+)$")
_ABORT_PATH = re.compile(r"^/api/v1/jobs/([0-9a-zA-Z_-]+)/abort$")


class _Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(host, port, ports, jobs):
    """Return an HTTP server for the API. `ports` is a PortManager, `jobs` a JobManager."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path, query = urlparse.urlsplit(self.path)[2:4]
            if path == "/api/v1/health":
                self._send(200, self._health())
                return
            match = _JOB_PATH.match(path)
            if not match:
                self._send(404, {"error": "not_found"})
                return
            after = _parse_after(urlparse.parse_qs(query))
            if after is None:
                self._send(400, {"errors": [{"field": "after", "message": "must be a non-negative integer"}]})
                return
            status = jobs.status(match.group(1), after)
            if status is None:
                self._send(404, {"error": "unknown_job"})
            else:
                self._send(200, status)

        def do_POST(self):
            path = urlparse.urlsplit(self.path)[2]
            abort_match = _ABORT_PATH.match(path)
            if abort_match:
                self._read_body()
                status = jobs.abort(abort_match.group(1))
                if status is None:
                    self._send(404, {"error": "unknown_job"})
                else:
                    self._send(200, status)
                return
            if path != "/api/v1/jobs":
                self._send(404, {"error": "not_found"})
                return
            body = self._read_body()
            # The first check: every job request during a service stop gets the same answer.
            if jobs.stopping:
                self._send(503, {"error": "service_stopping"})
                return
            try:
                request = json.loads(body.decode("utf-8"))
            except ValueError:
                self._send(400, {"errors": [{"field": "body", "message": "must be valid JSON"}]})
                return
            try:
                job_id = jobs.create(request)
            except job_module.ServiceStopping:
                self._send(503, {"error": "service_stopping"})
            except job_module.UnknownTarget as error:
                self._send(404, {"error": "not_found", "message": str(error)})
            except job_module.InvalidJob as error:
                self._send(400, {"errors": error.errors})
            except job_module.PortBusy:
                self._send(409, {"error": "port_busy"})
            else:
                self._send(202, {"job_id": job_id})

        do_PUT = do_DELETE = do_GET

        def _health(self):
            snapshot = ports.snapshot()
            for port_id, entry in snapshot.items():
                entry["job_id"] = jobs.running_job_id(port_id)
            return {"version": __version__, "ports": snapshot}

        def _read_body(self):
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length)

        def _send(self, status, body):
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            pass

    return _Server((host, port), Handler)


def _parse_after(query):
    """Return the `after` cursor of a query (default 0), or None if it is not valid."""
    values = query.get("after", ["0"])
    if len(values) != 1 or not values[0].isdigit():
        return None
    return int(values[0])


def serve_in_thread(server):
    """Serve requests in a daemon thread. Return the thread."""
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()
    return thread
