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
# Cause code of a job that lost the serial dialog.
CAUSE_COMMUNICATION_LOST = "communication_lost"

# Failure kinds after which a step before MEAS can be repeated. A port error is
# a host problem, not a disturbance of the dialog: it is never repeated.
RETRYABLE_KINDS = frozenset([
    "no_response", "incomplete_response", "malformed_response", "unexpected_traffic",
])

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
    # V1: provisional rule. The dialog counts as synchronized again when no byte
    # arrives for this many seconds. Used only before MEAS (see Link.resynchronize).
    QUIET_S = 0.2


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

    def __init__(self, serial_port, trace, timeout_s, framing=Framing, max_retries=0):
        self._serial = serial_port
        # How often a step before MEAS may be repeated (limits.max_retries).
        self.max_retries = max_retries
        self._trace = trace
        self._timeout_s = timeout_s
        self._framing = framing
        self._synchronized = True
        self.events = 0
        # True as soon as MEAS was sent. After that, no step is ever repeated.
        self.meas_sent = False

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
        if text == "MEAS":
            self.meas_sent = True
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
            if byte and time.time() >= deadline:
                # Bytes that keep arriving must not extend the wait.
                partial += byte
                byte = b""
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

    def resynchronize(self):
        """Read and log all pending bytes until the line is quiet. Return True on success.

        The dialog counts as synchronized again when no byte arrives for
        `Framing.QUIET_S` seconds. A late acknowledgement or stray bytes are
        logged, never hidden. If bytes still arrive after the command timeout,
        return False: the dialog stays unsynchronized, and nothing may be sent.
        Only the bounded retry before MEAS uses this method.
        """
        quiet_s = self._framing.QUIET_S
        deadline = time.time() + self._timeout_s + quiet_s
        last_byte = time.time()
        drained = b""
        while True:
            try:
                byte = self._serial.read(1)
            except Exception as error:
                self._synchronized = False
                raise CommunicationError("port_error", "read failed: %s" % error)
            now = time.time()
            if byte:
                drained += byte
                last_byte = now
            elif now - last_byte >= quiet_s:
                break
            if now >= deadline:
                if drained:
                    self._trace.rx(drained)
                return False
        if drained:
            self._trace.rx(drained)
            self._trace.warning("discarded %d bytes that belong to no current step" % len(drained))
        self._synchronized = True
        return True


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


def cleanup(link, trace, commands):
    """Send the cleanup commands while the dialog stays synchronized.

    Report each failed step. Stop at the first failure: the service sends
    nothing blindly when framing is lost. A cleanup step is never repeated.
    Return True only if the instrument acknowledged every step. A step that
    was only sent is not a success.
    """
    for command in commands:
        try:
            link.command(command)
        except CommunicationError as error:
            trace.error("cleanup step %s failed (%s): %s; output state is uncertain" % (
                command, error.kind, error))
            return False
    trace.info("cleanup completed: %s" % ", ".join(commands))
    return True


def before_meas(link, trace, name, exchange, cleanup_commands):
    """Run one communication step before MEAS and repeat it a bounded number of times.

    `exchange()` sends the step and returns its value. After a timeout, an
    incomplete or malformed reply, or stray bytes, the step is repeated up to
    `link.max_retries` times, but only after the dialog is synchronized again.
    When the limit is reached, run `cleanup_commands` (if the dialog is
    synchronized) and raise JobFailed with `communication_lost`.

    A step is never repeated once MEAS was sent: a lost reply then does not
    show whether a test started (docs/device/safety-and-recovery.md).
    """
    attempts = link.max_retries + 1
    attempt = 1
    while True:
        try:
            return exchange()
        except CommunicationError as error:
            if error.kind not in RETRYABLE_KINDS or link.meas_sent:
                raise
            trace.warning("step %s failed on attempt %d of %d (%s): %s" % (
                name, attempt, attempts, error.kind, error))
            if not link.resynchronize():
                message = "communication not synchronized again after step %s; nothing more is sent" % name
                trace.error(message)
                raise JobFailed(CAUSE_COMMUNICATION_LOST, message)
            trace.info("communication synchronized again")
            if attempt >= attempts:
                message = "step %s failed %d times; the retry limit is reached" % (name, attempts)
                trace.error(message)
                if cleanup_commands:
                    cleanup(link, trace, cleanup_commands)
                raise JobFailed(CAUSE_COMMUNICATION_LOST, message)
            attempt += 1
            trace.info("repeating step %s: attempt %d of %d" % (name, attempt, attempts))


def command_before_meas(link, trace, text, cleanup_commands):
    """Send a command before MEAS with the bounded retry of `before_meas`."""
    before_meas(link, trace, text, lambda: link.command(text), cleanup_commands)


def query_before_meas(link, trace, text, cleanup_commands, parse=None):
    """Send a query before MEAS with the bounded retry. Return the (parsed) reply.

    `parse(reply)` can raise CommunicationError for a malformed reply. Then
    the query is repeated as well.
    """
    def exchange():
        reply = link.query(text)
        return reply if parse is None else parse(reply)
    return before_meas(link, trace, text, exchange, cleanup_commands)


def _identity_reply(reply):
    """Return the reply of `*IDN?`. Raise CommunicationError if it has stray bytes.

    An identity is printable ASCII. Other bytes are a disturbance of the
    dialog, not proof of another instrument, so the query can be repeated.
    """
    for char in reply:
        if not 0x20 <= ord(char) < 0x7F:
            raise CommunicationError("malformed_response", "stray bytes in *IDN? reply %s" % escape(reply))
    return reply


def identify(link, trace):
    """Enter remote mode and return the identity. Raise NotIdentified for another instrument."""
    command_before_meas(link, trace, "REM", ["GTL"])
    reply = query_before_meas(link, trace, "*IDN?", ["GTL"], _identity_reply)
    identity = parse_identity(reply)
    if identity is None:
        raise NotIdentified("*IDN? reply does not identify a %s: %s" % (MODEL, escape(reply)))
    trace.info("instrument identified: %s %s, firmware %s" % (
        identity["manufacturer"], identity["model"], identity["firmware"]))
    return identity


def readiness(link, trace, publish_identity):
    """Run the readiness check: `REM`, `*IDN?`, `*STB?`, `GTL`. Configure nothing.

    Call `publish_identity(identity)` as soon as the instrument is identified.
    Return the result: the identity and the decoded status byte. Each step
    has the bounded retry of `before_meas`.
    """
    identity = identify(link, trace)
    publish_identity(identity)
    status = query_before_meas(link, trace, "*STB?", ["GTL"], decode_status)
    trace.info("status byte %d: %s" % (status["raw"], _describe(status)))
    command_before_meas(link, trace, "GTL", [])
    return {"identity": identity, "status": status}


def _describe(status):
    """Return the set status flags as text."""
    names = ("interlock_closed", "instrument_error", "test_running", "pass_indication")
    return ", ".join(name for name in names if status[name]) or "no flag set"
