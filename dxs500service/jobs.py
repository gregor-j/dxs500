# -*- coding: utf-8 -*-
"""Jobs: one task per port, its state, its protocol, and its log messages."""
from __future__ import print_function

import re
import threading
import time
import traceback
import uuid

from dxs500service import ac_hipot, dxs500, insulation_resistance, log as log_module, ports

INSTRUMENT = "dxs500"
TYPE_READINESS = "readiness"
TYPE_AC_HIPOT = "ac_hipot"
TYPE_INSULATION_RESISTANCE = "insulation_resistance"
# Seconds between status reads while a test runs, unless the configuration sets it.
DEFAULT_POLL_INTERVAL_S = 0.5

STATE_RUNNING = "running"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_ABORTED = "aborted"

CAUSE_NOT_IDENTIFIED = dxs500.CAUSE_NOT_IDENTIFIED
CAUSE_COMMUNICATION_LOST = dxs500.CAUSE_COMMUNICATION_LOST
CAUSE_PORT_UNAVAILABLE = "port_unavailable"
CAUSE_ABORTED_BY_CLIENT = dxs500.CAUSE_ABORTED_BY_CLIENT
# Cause code of a measurement job that the service stop aborted.
CAUSE_SERVICE_STOPPING = "service_stopping"
# Cause code of a job that an unexpected exception of the service ended (a programming error).
CAUSE_INTERNAL_ERROR = "internal_error"
# Result of a job that an internal error ended after MEAS. Partial values are never returned.
INTERNAL_ERROR_AFTER_MEAS_RESULT = {
    "state_unclear": True,
    "message": "an internal error occurred after MEAS; the test state is unclear",
}

# GELF fields that the service sets itself. A job context cannot use these names.
_RESERVED_FIELDS = frozenset([
    "id", "facility", "scope", "measure_instrument", "job_id", "job_type",
    "port", "service_version", "host", "direction", "raw",
])
_FIELD_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class UnknownTarget(Exception):
    """The instrument or the port is not known (HTTP 404)."""


class InvalidJob(Exception):
    """The job request is not valid (HTTP 400). `errors` lists the failing fields."""

    def __init__(self, errors):
        Exception.__init__(self, "invalid job request")
        self.errors = errors


class PortBusy(Exception):
    """The port already has a running job (HTTP 409)."""


class ServiceStopping(Exception):
    """The service stops and accepts no new job (HTTP 503)."""


class Protocol(object):
    """Protocol of one job: numbered lines for the status, and the same lines as GELF."""

    def __init__(self, log, fields):
        self._log = log
        self._fields = fields
        self._lines = []
        self._lock = threading.Lock()

    def line(self, level, message, **extra):
        """Add a protocol line and log it with the job context."""
        with self._lock:
            self._lines.append({
                "seq": len(self._lines) + 1,
                "timestamp": _iso(time.time()),
                "level": _LEVEL_NAMES[level],
                "message": message,
            })
        fields = dict(self._fields)
        fields.update(extra)
        self._log.emit(level, message, fields)

    def lines_after(self, seq):
        """Return the lines with a sequence number greater than `seq`."""
        with self._lock:
            return list(self._lines[seq:])

    # The methods below are the trace interface of the DXS500 driver.
    def tx(self, data):
        self.line(log_module.INFO, "tx: " + dxs500.escape(data),
                  direction="tx", raw=dxs500.escape(data))

    def rx(self, data):
        self.line(log_module.INFO, "rx: " + dxs500.escape(data),
                  direction="rx", raw=dxs500.escape(data))

    def info(self, message):
        self.line(log_module.INFO, message)

    def warning(self, message):
        self.line(log_module.WARNING, message)

    def error(self, message):
        self.line(log_module.ERROR, message)


# Abort cause -> (protocol line of a measurement job, protocol line of a readiness check).
_ABORT_LINES = {
    CAUSE_ABORTED_BY_CLIENT: ("abort requested by the client application",
                              "abort ignored: a readiness check always runs to its end"),
    CAUSE_SERVICE_STOPPING: ("abort requested: the service is stopping",
                             "the service is stopping: a readiness check runs to its end"),
}

_LEVEL_NAMES = {log_module.INFO: "info", log_module.WARNING: "warning", log_module.ERROR: "error"}


def _iso(timestamp):
    """Return a UTC timestamp with milliseconds in ISO 8601 form."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(timestamp)) + ".%03dZ" % (
        int((timestamp % 1) * 1000)
    )


class Job(object):
    """State, cause, result, and protocol of one job."""

    def __init__(self, job_id, job_type, port, context, protocol, parameters=None):
        self.id = job_id
        self.type = job_type
        self.port = port
        self.context = context
        self.protocol = protocol
        # The effective (validated and normalized) parameters; None for a readiness check.
        self.parameters = parameters
        self.state = STATE_RUNNING
        self.cause = None
        self.result = None
        self.instrument = None
        # Set at the first abort request. The workflow reads it.
        self.abort_requested = threading.Event()
        # Cause code of the first abort request. A later request does not change it.
        self.abort_cause = None
        self._lock = threading.Lock()

    def finish(self, state, cause=None, result=None):
        """Set the final state. Set it last, so that a reader never sees a partial end."""
        with self._lock:
            if state == STATE_COMPLETED and self.abort_requested.is_set():
                self.protocol.info("abort ignored: the test had already ended")
            self.cause = cause
            self.result = result
            self.state = state

    def request_abort(self, cause=CAUSE_ABORTED_BY_CLIENT):
        """Ask the workflow to abort the job for `cause`. Return nothing.

        `cause` is CAUSE_ABORTED_BY_CLIENT or CAUSE_SERVICE_STOPPING. A job
        that has ended stays unchanged. A readiness check always runs to its
        end. The first request sets the cause; the protocol records it before
        the workflow can read it. A later request is only recorded.
        """
        request_line, readiness_line = _ABORT_LINES[cause]
        with self._lock:
            if self.state != STATE_RUNNING:
                return
            if self.type == TYPE_READINESS:
                self.protocol.info(readiness_line)
                return
            if self.abort_requested.is_set():
                self.protocol.info("%s; the abort continues with the cause %s" % (
                    request_line, self.abort_cause))
                return
            self.abort_cause = cause
            self.protocol.warning(request_line)
            self.abort_requested.set()

    def set_instrument(self, identity):
        """Remember the identity of the instrument."""
        self.instrument = identity

    def status(self, after):
        """Return the status with the protocol lines after sequence number `after`."""
        with self._lock:
            state, cause, result = self.state, self.cause, self.result
        return {
            "id": self.id,
            "type": self.type,
            "port": self.port,
            "state": state,
            "cause": cause,
            "result": result,
            "parameters": self.parameters,
            "instrument": self.instrument,
            "lines": self.protocol.lines_after(after),
        }


class JobManager(object):
    """Create jobs and run them, one at a time per port."""

    def __init__(self, config, ports, log):
        self._config = config
        self._ports = ports
        self._log = log
        self._timeout_s = config["limits"]["command_timeout_s"]
        self._max_retries = config["limits"]["max_retries"]
        self._quiet_s = config["limits"].get("quiet_period_s", dxs500.Framing.QUIET_S)
        self._job_timeout_s = config["limits"]["job_timeout_s"]
        self._poll_interval_s = config["limits"].get("status_poll_interval_s", DEFAULT_POLL_INTERVAL_S)
        self._lock = threading.Lock()
        self._jobs = {}  # job id -> Job; only the last job of each port stays
        self._last = {}  # port id -> last Job of the port
        self._runs = []  # (Job, Thread) of each started job
        self._stopping = False

    def create(self, request):
        """Validate `request` (a decoded JSON body), start the job, and return its id.

        Raise ServiceStopping, UnknownTarget, InvalidJob, or PortBusy.
        Validation happens before any byte goes to the instrument.
        """
        if not isinstance(request, dict):
            raise InvalidJob([{"field": "body", "message": "must be a JSON object"}])
        if request.get("instrument") != INSTRUMENT:
            raise UnknownTarget("unknown instrument")
        port = request.get("port")
        if not isinstance(port, basestring) or port not in self._config["ports"]:
            raise UnknownTarget("unknown port")
        job_type = request.get("type")
        errors = []
        parameters = None
        if job_type == TYPE_AC_HIPOT:
            parameters, parameter_errors = ac_hipot.validate(request.get("parameters"))
            errors.extend(parameter_errors)
        elif job_type == TYPE_INSULATION_RESISTANCE:
            parameters, parameter_errors = insulation_resistance.validate(request.get("parameters"))
            errors.extend(parameter_errors)
        elif job_type != TYPE_READINESS:
            errors.append({"field": "type", "message": "must be one of: %s, %s, %s" % (
                TYPE_READINESS, TYPE_AC_HIPOT, TYPE_INSULATION_RESISTANCE)})
        context = request.get("context", {})
        errors.extend(_check_context(context))
        if errors:
            raise InvalidJob(errors)
        with self._lock:
            if self._stopping:
                raise ServiceStopping()
            last = self._last.get(port)
            if last is not None and last.state == STATE_RUNNING:
                raise PortBusy(port)
            job_id = uuid.uuid4().hex
            fields = dict(context)
            fields.update({
                "measure_instrument": "DXS500",
                "job_id": job_id,
                "job_type": job_type,
                "port": port,
            })
            job = Job(job_id, job_type, port, context, Protocol(self._log, fields), parameters)
            if last is not None:
                del self._jobs[last.id]
            self._jobs[job_id] = job
            self._last[port] = job
            thread = threading.Thread(target=self._run, args=(job,))
            thread.daemon = True
            # Start the thread under the lock: stop() then sees every created job as alive,
            # aborts it, and waits for it. A job started after the selection of stop() could
            # send MEAS after the ports are closed.
            thread.start()
            self._runs.append((job, thread))
        return job_id

    def status(self, job_id, after=0):
        """Return the status of a job, or None for an unknown id."""
        with self._lock:
            job = self._jobs.get(job_id)
        return None if job is None else job.status(after)

    def abort(self, job_id):
        """Abort a job and return its current status, or None for an unknown id.

        The workflow stops the test, runs the cleanup, and ends the job. A job
        that has already ended stays unchanged.
        """
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            return None
        job.request_abort()
        return job.status(0)

    def running_job_id(self, port):
        """Return the id of the running job of a port, or None."""
        with self._lock:
            job = self._last.get(port)
        return job.id if job is not None and job.state == STATE_RUNNING else None

    @property
    def stopping(self):
        """True after the start of the service stop: the manager accepts no new job."""
        with self._lock:
            return self._stopping

    def stop(self, timeout_s):
        """Refuse new jobs, abort the running measurement jobs, and wait for all jobs to end.

        The wait has one deadline for all jobs: `timeout_s` seconds from now.
        A readiness check runs to its end. For each job that still runs at the
        deadline, log `shutdown timeout` and write a protocol error line. The
        state of that job stays unchanged: the service does not know it.
        """
        with self._lock:
            self._stopping = True
            runs = [(job, thread) for job, thread in self._runs if thread.is_alive()]
        for job, _ in runs:
            job.request_abort(CAUSE_SERVICE_STOPPING)
        deadline = time.time() + timeout_s
        for _, thread in runs:
            thread.join(max(0.0, deadline - time.time()))
        for job, thread in runs:
            if thread.is_alive():
                # Closing the port does not stop a test: the instrument state is unclear.
                self._log.error("shutdown timeout", port=job.port, job_id=job.id)
                job.protocol.error("service stop timeout: the instrument state is unclear")

    def _run(self, job):
        """Run a job to its end. Never raise."""
        protocol = job.protocol
        protocol.info("job started: %s on port %s" % (job.type, job.port))
        try:
            self._execute(job)
        except Exception:
            # Last resort: an error outside the workflow handler. Nothing more is sent.
            self._report_internal_error(job, "internal error")
            job.finish(STATE_FAILED, CAUSE_INTERNAL_ERROR)
        protocol.info("job ended: state %s, cause %s" % (job.state, job.cause))

    def _report_internal_error(self, job, label):
        """Write a short protocol line and send the full traceback as GELF `job crash`.

        Call it only inside an `except` block: it reads the current exception.
        """
        trace_text = traceback.format_exc()
        job.protocol.error("%s: %s" % (label, trace_text.splitlines()[-1]))
        self._log.error("job crash", full_message=trace_text, job_id=job.id)

    def _end_after_internal_error(self, job, link):
        """End the job `internal_error` after the cleanup of the reached phase.

        Call it only inside an `except` block. The cleanup runs only if the
        dialog is still synchronized; otherwise nothing is sent. An unexpected
        exception in the cleanup stops it: there is no second cleanup attempt.
        After MEAS, the result states that the test state is unclear.
        """
        self._report_internal_error(job, "internal error")
        if not link.synchronized:
            job.protocol.error("the dialog is not synchronized; nothing is sent")
        else:
            try:
                dxs500.cleanup(link, link.phase_cleanup)
            except Exception:
                self._report_internal_error(job, "internal error in the cleanup")
        # After MEAS, the result states that the test state is unclear, whatever the cleanup did.
        result = dict(INTERNAL_ERROR_AFTER_MEAS_RESULT) if link.meas_sent else None
        job.finish(STATE_FAILED, CAUSE_INTERNAL_ERROR, result)

    def _execute(self, job):
        protocol = job.protocol
        try:
            serial_port = self._ports.take_over(job.port, protocol)
        except ports.TakeoverFailed:
            # take_over has already written the reason to the protocol.
            job.finish(STATE_FAILED, CAUSE_PORT_UNAVAILABLE)
            return
        except Exception as error:
            protocol.error("cannot open the serial port: %s" % error)
            job.finish(STATE_FAILED, CAUSE_PORT_UNAVAILABLE)
            return
        link = dxs500.Link(serial_port, protocol, self._timeout_s, max_retries=self._max_retries,
                           quiet_s=self._quiet_s)
        try:
            if job.type == TYPE_AC_HIPOT:
                result = ac_hipot.run(
                    link, job.parameters, job.set_instrument,
                    self._poll_interval_s, self._job_timeout_s, job.abort_requested)
            elif job.type == TYPE_INSULATION_RESISTANCE:
                result = insulation_resistance.run(
                    link, job.parameters, job.set_instrument,
                    self._poll_interval_s, self._job_timeout_s, job.abort_requested)
            else:
                result = dxs500.readiness(link, job.set_instrument)
        except dxs500.NotIdentified:
            job.finish(STATE_FAILED, CAUSE_NOT_IDENTIFIED)
        except dxs500.Aborted:
            # An abort is not a failure. The first abort request gives the cause.
            job.finish(STATE_ABORTED, job.abort_cause)
        except dxs500.JobFailed as error:
            job.finish(STATE_FAILED, error.cause, error.result)
        except dxs500.CommunicationError as error:
            protocol.error("%s: %s" % (error.kind, error))
            job.finish(STATE_FAILED, CAUSE_COMMUNICATION_LOST)
        except Exception:
            self._end_after_internal_error(job, link)
        else:
            job.finish(STATE_COMPLETED, result=result)


def _check_context(context):
    """Return the errors of a job context: an object of string fields without reserved names."""
    if not isinstance(context, dict):
        return [{"field": "context", "message": "must be an object"}]
    errors = []
    for name, value in context.items():
        where = "context.%s" % name
        if not _FIELD_NAME.match(name) or name in _RESERVED_FIELDS:
            errors.append({"field": where, "message": "name is not allowed"})
        elif not isinstance(value, basestring):
            errors.append({"field": where, "message": "must be a string"})
    return errors
