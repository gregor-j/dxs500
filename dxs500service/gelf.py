# -*- coding: utf-8 -*-
"""Send GELF 1.1 messages over UDP (uncompressed, one JSON datagram each)."""
from __future__ import print_function

import json
import socket
import time

from dxs500service import __version__

SCOPE = "measure_instruments"


class GelfSender(object):
    """Send log messages to the central log server. Delivery is best effort."""

    def __init__(self, host, port, facility):
        self._address = (host, port)
        self._facility = facility
        self._host = socket.gethostname()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(self, level, short_message, full_message=None, **fields):
        """Send one message. `fields` become additional GELF fields."""
        self.send_fields(level, short_message, full_message, fields)

    def send_fields(self, level, short_message, full_message, fields):
        """Send one message. `fields` (a dict) become additional GELF fields.

        Use this method when the field names come from outside: a name such as
        `level` cannot collide with an argument.
        """
        message = {
            "version": "1.1",
            "host": self._host,
            "short_message": short_message,
            "timestamp": time.time(),
            "level": level,
            "_facility": self._facility,
            "_scope": SCOPE,
            "_service_version": __version__,
        }
        if full_message:
            message["full_message"] = full_message
        for name, value in fields.items():
            message["_" + name] = value
        try:
            self._socket.sendto(json.dumps(message).encode("utf-8"), self._address)
        except (socket.error, UnicodeError):
            pass
