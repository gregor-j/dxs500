# -*- coding: utf-8 -*-
"""Scriptable DXS500 simulator that replaces the serial port in tests.

It implements the subset of the pyserial interface that the service uses:
`write`, `read`, `close`, `is_open`. It plays byte-level responses and records
every received byte. The scenarios are ILLUSTRATIVE: they follow the workflows
in docs/device/. Observations of a real instrument replace them later.
"""
from __future__ import print_function

import threading
import time

XON = b"\x11"
CR = b"\r"


def default_replies(identity=b"SEFELEC,DXS500,0001,V1.00", status=0x01):
    """Return the replies of an idle instrument: message -> bytes to play."""
    return {
        b"REM\n": XON,
        b"*IDN?\n": identity + CR + XON,
        b"*STB?\n": b"#H%02X" % status + CR + XON,
        b"GTL\n": XON,
    }


class Dxs500Simulator(object):
    """Answer each complete message (ending in LF) with the scripted bytes."""

    def __init__(self, replies=None):
        """`replies` maps a message (with LF) to the bytes to play. A missing message is not answered."""
        self.replies = default_replies() if replies is None else replies
        self.received = b""
        self.is_open = True
        self.timeout = 0.05
        self._pending = b""
        self._out = bytearray()
        self._cond = threading.Condition()

    def messages(self):
        """Return the received messages without their LF."""
        return [m for m in self.received.split(b"\n")[:-1]]

    def write(self, data):
        """Record bytes. Play the reply of each complete message."""
        with self._cond:
            self.received += data
            self._pending += data
            while b"\n" in self._pending:
                message, _, self._pending = self._pending.partition(b"\n")
                reply = self.replies.get(message + b"\n", b"")
                if isinstance(reply, list):
                    # A list scripts successive replies; the last one repeats.
                    reply = reply.pop(0) if len(reply) > 1 else reply[0]
                self._out.extend(reply)
            self._cond.notify_all()
        return len(data)

    def inject(self, data):
        """Play bytes at once, as an asynchronous event or stray traffic."""
        with self._cond:
            self._out.extend(data)
            self._cond.notify_all()

    def read(self, size=1):
        """Return up to `size` bytes. Return fewer after `timeout` seconds without data."""
        deadline = time.time() + self.timeout
        with self._cond:
            while not self._out:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return b""
                self._cond.wait(remaining)
            data = bytes(self._out[:size])
            del self._out[:size]
            return data

    def close(self):
        """Close the simulated port."""
        self.is_open = False
