# -*- coding: utf-8 -*-
"""HTTP server of the service (API version 1)."""
from __future__ import print_function

import json
import threading
from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer
from SocketServer import ThreadingMixIn

from dxs500service import __version__


class _Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(host, port, ports):
    """Return an HTTP server that reports the state of `ports` (a PortManager)."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/v1/health":
                self._send(200, {"version": __version__, "ports": ports.snapshot()})
            else:
                self._send(404, {"error": "not_found"})

        do_POST = do_PUT = do_DELETE = do_GET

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


def serve_in_thread(server):
    """Serve requests in a daemon thread. Return the thread."""
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()
    return thread
