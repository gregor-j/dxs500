# -*- coding: utf-8 -*-
"""DXS500 driver: serial framing, identification, status decoding, readiness check.

The driver does not know HTTP or jobs. It talks to a serial object (the
pyserial subset `write`, `read`, `close`) and reports to a protocol log object
with the methods `tx`, `rx`, `info`, `warning`.
"""
from __future__ import print_function

import re
import time

# Cause code of a measurement job that the client application aborted.
CAUSE_ABORTED_BY_CLIENT = "aborted_by_client"

MODEL = "DXS500"


class Framing(object):
    """Byte-level framing rules of the serial dialog.

    All framing details that are still unverified (V1 in
    docs/device/serial-communication.md) are in this class. Change them here only.
    """

    # LF ends each outgoing message.
    COMMAND_END = b"\n"
    # XON marks the end of processing of a message. It is evidence, not flow control.
    ACK = b"\x11"
    # V1: the CR end of an ordinary query response is not verified for all queries.
    REPLY_END = b"\r"
    # `Z` is an asynchronous event. It counts as an event only between other items.
    EVENT = b"Z"


class CommunicationError(Exception):
    """The dialog failed. `kind` tells how it failed.

    Kinds: `no_response`, `incomplete_response`, `malformed_response`,
    `unexpected_traffic`, `port_error`, `unsynchronized`.
    """

    def __init__(self, kind, message):
        Exception.__init__(self, message)
        self.kind = kind


def escape(data):
    """Return `data` as printable text. Control characters are escaped, never stripped."""
    out = []
    for char in data:
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif 0x20 <= code < 0x7F:
            out.append(char)
        else:
            out.append("\\x%02x" % code)
    return "".join(out)


class Link(object):
    """One serial dialog. Send messages and read acknowledgement, reply, and events apart."""

    def __init__(self, serial_port, trace, timeout_s, framing=Framing):
        self._serial = serial_port
        self._trace = trace
        self._timeout_s = timeout_s
        self._framing = framing
        self._synchronized = True
        self.events = 0

    def command(self, text):
        """Send a message and wait for its acknowledgement."""
        self._send(text)
        self._receive(expect_reply=False)

    def query(self, text):
        """Send a query. Return the reply without its end byte."""
        self._send(text)
        return self._receive(expect_reply=True)

    def _send(self, text):
        if not self._synchronized:
            raise CommunicationError("unsynchronized", "refusing to send: framing is lost")
        data = text.encode("ascii") + self._framing.COMMAND_END
        self._trace.tx(data)
        try:
            self._serial.write(data)
        except Exception as error:
            self._synchronized = False
            raise CommunicationError("port_error", "write failed: %s" % error)

    def _receive(self, expect_reply):
        """Read until the acknowledgement (and the reply, if expected) arrived."""
        framing = self._framing
        deadline = time.time() + self._timeout_s
        acked = False
        reply = None
        partial = b""
        while not (acked and (reply is not None or not expect_reply)):
            try:
                byte = self._serial.read(1)
            except Exception as error:
                self._synchronized = False
                raise CommunicationError("port_error", "read failed: %s" % error)
            if not byte:
                if time.time() >= deadline:
                    self._synchronized = False
                    if partial:
                        self._trace.rx(partial)
                        raise CommunicationError(
                            "incomplete_response", "response ended without end byte"
                        )
                    raise CommunicationError(
                        "no_response",
                        "no %s within %.1f s" % ("acknowledgement" if not acked else "reply", self._timeout_s),
                    )
                continue
            if byte == framing.ACK and not partial:
                self._trace.rx(byte)
                if acked:
                    self._fail("unexpected_traffic", "second acknowledgement")
                acked = True
            elif byte == framing.EVENT and not partial:
                self._trace.rx(byte)
                self.events += 1
                self._trace.info("event Z received; it is no proof of a result")
            elif byte == framing.REPLY_END:
                partial += byte
                self._trace.rx(partial)
                if not expect_reply or reply is not None:
                    self._fail("unexpected_traffic", "unexpected reply %s" % escape(partial))
                reply = partial[:-1]
                partial = b""
            else:
                partial += byte
        return reply

    def _fail(self, kind, message):
        self._synchronized = False
        raise CommunicationError(kind, message)


_STATUS_REPLY = re.compile(r"^#H([0-9A-Fa-f]{1,2})$")


def decode_status(reply):
    """Return the decoded status byte of a `*STB?` reply (see docs/device/status-and-errors.md)."""
    match = _STATUS_REPLY.match(reply)
    if not match:
        raise CommunicationError("malformed_response", "malformed status reply %s" % escape(reply))
    value = int(match.group(1), 16)
    return {
        "raw": value,
        "interlock_closed": bool(value & 0x01),
        "instrument_error": bool(value & 0x02),
        "test_running": bool(value & 0x04),
        "pass_indication": bool(value & 0x08),
        "esr_summary": bool(value & 0x20),
        "stb_summary": bool(value & 0x40),
    }


def parse_identity(reply):
    """Return the identity of a `*IDN?` reply, or None if it does not identify a DXS500."""
    fields = [field.strip() for field in reply.split(",")]
    if len(fields) != 4 or MODEL not in fields[1].upper():
        return None
    return {
        "manufacturer": fields[0],
        "model": fields[1],
        "serial_number": fields[2],
        "firmware": fields[3],
    }


_EVENT_REPLY = re.compile(r"^#H([0-9A-Fa-f]{1,2})$")


def decode_event_register(reply):
    """Return the decoded event byte of a `*ESR?` reply (see docs/device/status-and-errors.md)."""
    match = _EVENT_REPLY.match(reply)
    if not match:
        raise CommunicationError("malformed_response", "malformed event reply %s" % escape(reply))
    value = int(match.group(1), 16)
    return {
        "raw": value,
        "dialog_error_range_or_context": bool(value & 0x10),
        "dialog_error_command": bool(value & 0x20),
        "power_on": bool(value & 0x80),
    }


class JobFailed(Exception):
    """A workflow ended without a valid result. `cause` is the stable cause code."""

    def __init__(self, cause, message, result=None):
        Exception.__init__(self, message)
        self.cause = cause
        self.result = result


class Aborted(Exception):
    """The client application aborted the job. The cleanup ran as far as possible.

    An abort is not a failure: the job ends `aborted` with CAUSE_ABORTED_BY_CLIENT.
    """


class NotIdentified(Exception):
    """The instrument on the port is not a DXS500."""


def identify(link, trace):
    """Enter remote mode and return the identity. Raise NotIdentified for another instrument."""
    link.command("REM")
    reply = link.query("*IDN?")
    identity = parse_identity(reply)
    if identity is None:
        raise NotIdentified("*IDN? reply does not identify a %s: %s" % (MODEL, escape(reply)))
    trace.info("instrument identified: %s %s, firmware %s" % (
        identity["manufacturer"], identity["model"], identity["firmware"]))
    return identity


def readiness(link, trace, publish_identity):
    """Run the readiness check: `REM`, `*IDN?`, `*STB?`, `GTL`. Configure nothing.

    Call `publish_identity(identity)` as soon as the instrument is identified.
    Return the result: the identity and the decoded status byte.
    """
    identity = identify(link, trace)
    publish_identity(identity)
    status = decode_status(link.query("*STB?"))
    trace.info("status byte %d: %s" % (status["raw"], _describe(status)))
    link.command("GTL")
    return {"identity": identity, "status": status}


def _describe(status):
    """Return the set status flags as text."""
    names = ("interlock_closed", "instrument_error", "test_running", "pass_indication")
    return ", ".join(name for name in names if status[name]) or "no flag set"
