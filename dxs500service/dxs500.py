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
# Cause code of a job whose instrument is not a DXS500, or whose identity stays garbled.
CAUSE_NOT_IDENTIFIED = "instrument_not_identified"

# Cleanup commands of the error path and of an abort. Remote mode only: give local control back.
CLEANUP_REMOTE = ("GTL",)
# Inside a menu (CONF, HIP, MEG), or after a failed context command: leave the menu first.
CLEANUP_MENU = ("QUIT", "GTL")
# After MEAS: stop the test first.
CLEANUP_TEST = ("STOP", "QUIT", "GTL")

# The cleanup of the phase that a sent command reaches. A command that is not
# in this table keeps the phase. The phase changes when the command is sent,
# because a command without acknowledgement can still have taken effect.
_PHASE_CLEANUP = {
    "REM": CLEANUP_REMOTE,
    "CONF": CLEANUP_MENU,
    "HIP": CLEANUP_MENU,
    "MEG": CLEANUP_MENU,
    "QUIT": CLEANUP_REMOTE,
    "MEAS": CLEANUP_TEST,
    "STOP": CLEANUP_MENU,
    "GTL": (),
}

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
    # Default of limits.quiet_period_s.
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

    def __init__(self, serial_port, trace, timeout_s, framing=Framing, max_retries=0, quiet_s=None):
        self._serial = serial_port
        # How often a step before MEAS may be repeated (limits.max_retries).
        self.max_retries = max_retries
        # The protocol log of the job. The workflow functions log to it as well.
        self.trace = trace
        self._timeout_s = timeout_s
        self._framing = framing
        self._quiet_s = framing.QUIET_S if quiet_s is None else quiet_s
        self._synchronized = True
        self.events = 0
        # True as soon as MEAS was sent. After that, no step is ever repeated.
        self.meas_sent = False
        # The cleanup of the reached phase. See phase_cleanup.
        self._phase_cleanup = CLEANUP_REMOTE
        # True from the start of a send until its acknowledgement (and reply) arrived.
        self._exchange_open = False

    @property
    def phase_cleanup(self):
        """Return the cleanup commands of the reached phase.

        The phase comes from the last sent command that changes it (see
        `_PHASE_CLEANUP`). The cleanup never contains a step that was already sent.
        """
        return self._phase_cleanup

    @property
    def synchronized(self):
        """Return True if a command can be sent: framing is intact and no exchange is open.

        An exchange that an internal error interrupted leaves the dialog not synchronized.
        """
        return self._synchronized and not self._exchange_open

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
        self._exchange_open = True
        if text == "MEAS":
            self.meas_sent = True
        self._phase_cleanup = _PHASE_CLEANUP.get(text, self._phase_cleanup)
        data = text.encode("ascii") + self._framing.COMMAND_END
        self.trace.tx(data)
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
                        self.trace.rx(partial)
                        raise CommunicationError(
                            "incomplete_response", "response ended without end byte"
                        )
                    raise CommunicationError(
                        "no_response",
                        "no %s within %.1f s" % ("acknowledgement" if not acked else "reply", self._timeout_s),
                    )
                continue
            if byte == framing.ACK and not partial:
                self.trace.rx(byte)
                if acked:
                    self._fail("unexpected_traffic", "second acknowledgement")
                acked = True
            elif byte == framing.EVENT and not partial:
                self.trace.rx(byte)
                self.events += 1
                self.trace.info("event Z received; it is no proof of a result")
            elif byte == framing.REPLY_END:
                partial += byte
                self.trace.rx(partial)
                if not expect_reply or reply is not None:
                    self._fail("unexpected_traffic", "unexpected reply %s" % escape(partial))
                reply = partial[:-1]
                partial = b""
            else:
                partial += byte
        self._exchange_open = False
        return reply

    def _fail(self, kind, message):
        self._synchronized = False
        raise CommunicationError(kind, message)

    def resynchronize(self):
        """Read and log all pending bytes until the line is quiet. Return True on success.

        The dialog counts as synchronized again when no byte arrives for the
        quiet period (limits.quiet_period_s, default `Framing.QUIET_S`). A late
        acknowledgement or stray bytes are logged, never hidden. If the line is
        not quiet within the command timeout plus the quiet period, return
        False: the dialog stays unsynchronized, and nothing may be sent.
        Only the bounded retry before MEAS uses this method.
        """
        quiet_s = self._quiet_s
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
                    self.trace.rx(drained)
                return False
        if drained:
            self.trace.rx(drained)
            self.trace.warning("discarded %d bytes that belong to no current step" % len(drained))
        self._synchronized = True
        # The failed exchange is over: its pending bytes are read and logged.
        self._exchange_open = False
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


def _identity_fields(reply):
    """Return the four fields of a `*IDN?` reply without surrounding whitespace, or None."""
    fields = [field.strip() for field in reply.split(",")]
    return fields if len(fields) == 4 else None


def parse_identity(reply):
    """Return the identity of a `*IDN?` reply, or None if it does not identify a DXS500."""
    fields = _identity_fields(reply)
    if fields is None or MODEL not in fields[1].upper():
        return None
    return {
        "manufacturer": fields[0],
        "model": fields[1],
        "serial_number": fields[2],
        "firmware": fields[3],
    }


_FAMILY_MODEL = re.compile(r"^[A-Z]*XS[0-9]*", re.IGNORECASE)


def is_same_family(reply):
    """Return True if a `*IDN?` reply identifies an instrument of the DXS500 command family.

    The reply must have exactly four comma-separated fields. Field 1
    (manufacturer) must contain SEFELEC. Field 2 (model) must match
    `^[A-Z]*XS[0-9]*` from its start: letters can come before XS, and other
    characters can follow. Both checks ignore case and surrounding whitespace.
    """
    fields = _identity_fields(reply)
    return (fields is not None and "SEFELEC" in fields[0].upper()
            and _FAMILY_MODEL.match(fields[1]) is not None)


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


def cleanup(link, commands):
    """Send the cleanup commands while the dialog stays synchronized.

    Report each failed step. Stop at the first failure: the service sends
    nothing blindly when framing is lost. A cleanup step is never repeated.
    Return True only if the instrument acknowledged every step. A step that
    was only sent is not a success.
    """
    if not commands:
        return True
    for command in commands:
        try:
            link.command(command)
        except CommunicationError as error:
            link.trace.error("cleanup step %s failed (%s): %s; output state is uncertain" % (
                command, error.kind, error))
            return False
    link.trace.info("cleanup completed: %s" % ", ".join(commands))
    return True


def fail(link, cause, message, commands, result=None):
    """Run the cleanup, then raise JobFailed. `result` states the outcome, if it is known."""
    link.trace.error(message)
    cleanup(link, commands)
    raise JobFailed(cause, message, result)


def abort_job(link, commands):
    """Run the cleanup `commands` after an abort of the client application, then raise Aborted."""
    link.trace.warning("the client application aborted the job")
    cleanup(link, commands)
    raise Aborted()


def query_after_meas(link, text, cleanup_commands, parse):
    """Send a query after MEAS once. Return the reply that `parse(reply)` decoded.

    A query after MEAS is never repeated. If the reply is complete but
    `parse` cannot decode it, the dialog stays synchronized: run
    `cleanup_commands`, then raise JobFailed with `communication_lost`. A lost
    reply or lost framing raises CommunicationError, and nothing more is sent.
    """
    reply = link.query(text)
    try:
        return parse(reply)
    except CommunicationError as error:
        fail(link, CAUSE_COMMUNICATION_LOST, "step %s failed after MEAS (%s): %s" % (text, error.kind, error),
             cleanup_commands)


def retry_before_meas(link, name, exchange, cleanup_commands, abort=None,
                      malformed_cause=CAUSE_COMMUNICATION_LOST):
    """Run one step before MEAS and repeat it a bounded number of times.

    `exchange()` sends the step and returns its value. After a timeout, an
    incomplete or malformed reply, or stray bytes, the step is repeated up to
    `link.max_retries` times, but only after the dialog is synchronized again.
    When the limit is reached, run `cleanup_commands` and raise JobFailed with
    `communication_lost`, or with `malformed_cause` if the last reply was
    malformed.

    `abort` is a threading.Event or None. If it is set after a failed attempt,
    run `cleanup_commands` and raise Aborted instead of a repetition.

    A step is never repeated once MEAS was sent: a lost reply then does not
    show whether a test started (docs/device/safety-and-recovery.md).
    """
    trace = link.trace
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
            synchronized = link.resynchronize()
            if synchronized:
                trace.info("communication synchronized again")
            if abort is not None and abort.is_set():
                # If the dialog is not synchronized, the cleanup sends nothing and reports it.
                abort_job(link, cleanup_commands)
            if not synchronized:
                message = "communication not synchronized again after step %s; nothing more is sent" % name
                trace.error(message)
                raise JobFailed(CAUSE_COMMUNICATION_LOST, message)
            if attempt >= attempts:
                cause = malformed_cause if error.kind == "malformed_response" else CAUSE_COMMUNICATION_LOST
                fail(link, cause, "step %s failed %d times; the retry limit is reached" % (name, attempts),
                     cleanup_commands)
            attempt += 1
            trace.info("repeating step %s: attempt %d of %d" % (name, attempt, attempts))


def command_with_retry(link, text, cleanup_commands, abort=None):
    """Send a command before MEAS with the bounded retry of `retry_before_meas`."""
    # Send the command and wait for its acknowledgement.
    retry_before_meas(link, text, lambda: link.command(text), cleanup_commands, abort)


def query_with_retry(link, text, cleanup_commands, parse=None, abort=None,
                     malformed_cause=CAUSE_COMMUNICATION_LOST):
    """Send a query before MEAS with the bounded retry. Return the (parsed) reply.

    `parse(reply)` can raise CommunicationError for a malformed reply. Then
    the query is repeated as well.
    """
    def exchange():
        reply = link.query(text)
        return reply if parse is None else parse(reply)
    return retry_before_meas(link, text, exchange, cleanup_commands, abort, malformed_cause)


def read_status(link, abort=None):
    """Read and decode the status byte before configuration, with the bounded retry."""
    return query_with_retry(link, "*STB?", CLEANUP_REMOTE, decode_status, abort)


def _identity_reply(reply):
    """Return the reply of `*IDN?`. Raise CommunicationError if it has stray bytes.

    An identity is printable ASCII. Other bytes are a disturbance of the
    dialog, not proof of another instrument, so the query can be repeated.
    """
    for char in reply:
        if not 0x20 <= ord(char) < 0x7F:
            raise CommunicationError("malformed_response", "stray bytes in *IDN? reply %s" % escape(reply))
    return reply


def identify(link, abort=None):
    """Enter remote mode and return the identity. Raise NotIdentified for another instrument.

    Before it raises NotIdentified, send `GTL` once as a cleanup step to an
    instrument of the same command family (see is_same_family) to give local
    control back. A failed `GTL` is not repeated. Send nothing more to an
    unknown instrument.

    If the `*IDN?` reply stays garbled until the retry limit, raise JobFailed
    with `instrument_not_identified`.
    """
    command_with_retry(link, "REM", CLEANUP_REMOTE, abort)
    reply = query_with_retry(link, "*IDN?", CLEANUP_REMOTE, _identity_reply, abort, CAUSE_NOT_IDENTIFIED)
    identity = parse_identity(reply)
    if identity is None:
        message = "*IDN? reply does not identify a %s: %s" % (MODEL, escape(reply))
        link.trace.error(message)
        if is_same_family(reply):
            link.trace.info("same-family instrument: giving local control back with GTL")
            if not cleanup(link, CLEANUP_REMOTE):
                link.trace.error("return to local control not confirmed")
        else:
            # Do not send GTL to an unknown instrument: its command set is not known.
            link.trace.warning("unknown instrument: local control not given back, nothing more is sent")
        raise NotIdentified(message)
    link.trace.info("instrument identified: %s %s, firmware %s" % (
        identity["manufacturer"], identity["model"], identity["firmware"]))
    return identity


def readiness(link, publish_identity):
    """Run the readiness check: `REM`, `*IDN?`, `*STB?`, `GTL`. Configure nothing.

    Call `publish_identity(identity)` as soon as the instrument is identified.
    Return the result: the identity and the decoded status byte. Each step
    has the bounded retry of `retry_before_meas`. An abort does not apply.
    """
    identity = identify(link)
    publish_identity(identity)
    status = read_status(link)
    link.trace.info("status byte %d: %s" % (status["raw"], _describe(status)))
    command_with_retry(link, "GTL", ())
    return {"identity": identity, "status": status}


def _describe(status):
    """Return the set status flags as text."""
    names = ("interlock_closed", "instrument_error", "test_running", "pass_indication")
    return ", ".join(name for name in names if status[name]) or "no flag set"
