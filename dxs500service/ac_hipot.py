# -*- coding: utf-8 -*-
"""AC Hipot test: parameter validation and the measurement workflow.

The workflow follows docs/device/hipot.md. All parameters are SI base units
(V, A, s). A setting whose serial contract is a verification blocker (V4-V7 in
docs/device/README.md) never gets a guessed value: `validate` reports it with
the cause `unverified_setting`.
"""
from __future__ import print_function

import re
import time

from dxs500service import dxs500

CAUSE_INTERLOCK_OPEN = "interlock_open"
CAUSE_INSTRUMENT_ERROR = "instrument_error"
CAUSE_DIALOG_ERROR = "dialog_error"
CAUSE_STATE_UNCLEAR = "state_unclear"
CAUSE_TEST_RUNNING_AT_START = "test_running_at_start"
CAUSE_UNVERIFIED_SETTING = "unverified_setting"

# Detection modes of `DET`. `OFF` is not allowed: a job needs current monitoring.
DETECTION_MODES = ("I", "FI", "I+DELTA", "FI+DELTA", "DELTA")
# Timing modes of `TIM`. `FAIL` is not allowed: it has no hold deadline, so a job would not end on its own.
TIMING_MODES = ("AUT", "UDIV2")
FILTER_MODES = ("NOR", "CAP", "RHT")
RAMP_DETECTION_MODES = ("OFF",) + DETECTION_MODES

PARAMETER_SETS = range(0, 10)
# Range of values that M states without contradiction (V4: the setup chapter and
# the command description disagree beyond these bounds).
VOLTAGE_V = (100, 5000)
VOLTAGE_COMMAND_MIN_V = 10
CURRENT_A = (0.0001, 0.0999)
CURRENT_MAX_A = 0.110
CURRENT_STEP_A = 0.0001
TIME_S = (0, 999)
HOLD_S = (1, 999)
# Software IMAX ramp detection needs rise and fall times of at least 2 s.
RAMP_CURRENT_MIN_TIME_S = 2

FREQUENCY_NOTE = "mains frequency of the AC Hipot test is not set or checked over the serial interface"

# Result of a job that finds a test running at its start: the earlier test is unknown.
STATE_UNCLEAR_RESULT = {"state_unclear": True, "message": "a test was running at the start; its state is unclear"}

# After this many not-running status reads without any evidence of a test, the start is unclear.
IDLE_POLLS_BEFORE_UNCLEAR = 3

_MEASUREMENT = re.compile(
    r"^VOLT\s+([-+]?[0-9.]+(?:[eE][-+]?[0-9]+)?)\s+AMP\s+([-+]?[0-9.]+(?:[eE][-+]?[0-9]+)?)$"
)


def _is_number(value):
    return isinstance(value, (int, long, float)) and not isinstance(value, bool)


def _is_whole(value):
    return _is_number(value) and float(value) == int(value)


def _multiple_of_step(value):
    """Return whether the current is a multiple of the 0.1 mA setting step."""
    steps = value / CURRENT_STEP_A
    return abs(steps - round(steps)) < 1e-6


def validate(parameters):
    """Check the `ac_hipot` parameters.

    Return `(effective, errors)`. `effective` is the normalized parameter
    object. Each error has `field` and `message`. An error with the cause
    `unverified_setting` also has `blocker` (the verification item).
    """
    errors = []
    if not isinstance(parameters, dict):
        return None, [{"field": "parameters", "message": "must be an object"}]

    def error(field, message):
        errors.append({"field": "parameters." + field, "message": message})

    def blocked(field, blocker, message):
        errors.append({
            "field": "parameters." + field,
            "message": message + " (verification blocker %s)" % blocker,
            "cause": CAUSE_UNVERIFIED_SETTING,
            "blocker": blocker,
        })

    def present(field):
        if field not in parameters or parameters[field] is None:
            error(field, "is required")
            return False
        return True

    def choice(field, allowed, hint=""):
        if not present(field):
            return None
        value = parameters[field]
        if not isinstance(value, basestring) or value not in allowed:
            error(field, "must be one of: %s%s" % (", ".join(allowed), hint))
            return None
        return value

    def flag(field):
        if not present(field):
            return None
        if not isinstance(parameters[field], bool):
            error(field, "must be true or false")
            return None
        return parameters[field]

    effective = {}

    known = ("parameter_set", "voltage_v", "upper_current_limit_a", "lower_current_limit_a",
             "detection_mode", "delta_current_threshold_a", "timing_mode", "rise_time_s",
             "hold_time_s", "fall_time_s", "filter_mode", "power_mode_m335",
             "ramp_detection_mode", "ramp_current_limit_a", "ramp_delta_current_threshold_a",
             "ramp_voltage_display", "ramp_current_display")
    for name in sorted(parameters):
        if name not in known:
            error(name, "is not a known parameter")

    # Parameter set.
    if present("parameter_set"):
        value = parameters["parameter_set"]
        if not _is_whole(value) or int(value) not in PARAMETER_SETS:
            error("parameter_set", "must be an integer from 0 to 9")
        else:
            effective["parameter_set"] = int(value)

    # AC voltage in V (integer, NR1).
    if present("voltage_v"):
        value = parameters["voltage_v"]
        if not _is_whole(value):
            error("voltage_v", "must be a whole number of volts")
        elif value < VOLTAGE_COMMAND_MIN_V or value > VOLTAGE_V[1]:
            error("voltage_v", "must be from %d V to %d V" % (VOLTAGE_COMMAND_MIN_V, VOLTAGE_V[1]))
        elif value < VOLTAGE_V[0]:
            blocked("voltage_v", "V4", "voltages below %d V are not verified" % VOLTAGE_V[0])
        else:
            effective["voltage_v"] = int(value)

    # Current limits in A.
    upper = None
    if present("upper_current_limit_a"):
        value = parameters["upper_current_limit_a"]
        if not _is_number(value):
            error("upper_current_limit_a", "must be a number of amperes")
        elif value < CURRENT_A[0] or value > CURRENT_MAX_A:
            error("upper_current_limit_a", "must be from %g A to %g A" % (CURRENT_A[0], CURRENT_MAX_A))
        elif value > CURRENT_A[1]:
            blocked("upper_current_limit_a", "V4",
                    "currents above %g A are not verified" % CURRENT_A[1])
        elif not _multiple_of_step(value):
            error("upper_current_limit_a", "must be a multiple of %g A" % CURRENT_STEP_A)
        else:
            upper = float(value)
            effective["upper_current_limit_a"] = upper

    if present("lower_current_limit_a"):
        value = parameters["lower_current_limit_a"]
        if value == "disabled":
            effective["lower_current_limit_a"] = "disabled"
        elif not _is_number(value):
            error("lower_current_limit_a", 'must be a number of amperes or "disabled"')
        elif value <= 0 or value > CURRENT_MAX_A:
            error("lower_current_limit_a", 'must be above 0 A and at most %g A, or "disabled"' % CURRENT_MAX_A)
        elif value > CURRENT_A[1]:
            blocked("lower_current_limit_a", "V4",
                    "currents above %g A are not verified" % CURRENT_A[1])
        elif not _multiple_of_step(value):
            # The manual does not state a separate resolution of the lower limit (V4).
            blocked("lower_current_limit_a", "V4",
                    "the resolution of the lower limit is not verified; use a multiple of %g A" % CURRENT_STEP_A)
        elif upper is not None and value >= upper:
            error("lower_current_limit_a", "must be below the upper current limit")
        else:
            effective["lower_current_limit_a"] = float(value)

    # Detection mode and its Delta-I threshold.
    detection = choice("detection_mode", DETECTION_MODES, "; OFF is not allowed")
    if detection is not None:
        effective["detection_mode"] = detection
        if "DELTA" in detection:
            if present("delta_current_threshold_a"):
                blocked("delta_current_threshold_a", "V7", "the scaling of the Delta-I threshold is not verified")
        elif "delta_current_threshold_a" in parameters:
            error("delta_current_threshold_a", "is not applicable to detection mode %s" % detection)

    # Timing: rise, hold, and fall in s.
    timing = choice("timing_mode", TIMING_MODES, "; the untimed mode is not allowed")
    if timing is not None:
        effective["timing_mode"] = timing
    for field, low_high in (("rise_time_s", TIME_S), ("hold_time_s", HOLD_S), ("fall_time_s", TIME_S)):
        if not present(field):
            continue
        value = parameters[field]
        if not _is_number(value):
            error(field, "must be a number of seconds")
        elif value < low_high[0] or value > low_high[1]:
            error(field, "must be from %d s to %d s" % low_high)
        elif not _is_whole(value):
            blocked(field, "V6", "fractional times are not verified; use whole seconds")
        else:
            effective[field] = int(value)

    # Setup and expert settings.
    filter_mode = choice("filter_mode", FILTER_MODES)
    if filter_mode is not None:
        effective["filter_mode"] = filter_mode
    for field in ("power_mode_m335", "ramp_voltage_display", "ramp_current_display"):
        value = flag(field)
        if value is not None:
            effective[field] = value
    ramp = choice("ramp_detection_mode", RAMP_DETECTION_MODES)
    if ramp is not None:
        effective["ramp_detection_mode"] = ramp
        needs_current = ramp in ("I", "FI", "I+DELTA", "FI+DELTA")
        needs_delta = "DELTA" in ramp
        if needs_current and present("ramp_current_limit_a"):
            blocked("ramp_current_limit_a", "V7", "the scaling of the ramp current threshold is not verified")
        if needs_delta and present("ramp_delta_current_threshold_a"):
            blocked("ramp_delta_current_threshold_a", "V7",
                    "the scaling of the ramp Delta-I threshold is not verified")
        if ramp in ("I", "I+DELTA"):
            # Software IMAX ramp detection (M p. 66).
            if parameters.get("ramp_current_display") is not True:
                error("ramp_current_display", "must be true for ramp detection mode %s" % ramp)
            for field in ("rise_time_s", "fall_time_s"):
                value = parameters.get(field)
                if _is_number(value) and value < RAMP_CURRENT_MIN_TIME_S:
                    error(field, "must be at least %d s for ramp detection mode %s" % (RAMP_CURRENT_MIN_TIME_S, ramp))
        for field, applies in (("ramp_current_limit_a", needs_current),
                               ("ramp_delta_current_threshold_a", needs_delta)):
            if not applies and field in parameters:
                error(field, "is not applicable to ramp detection mode %s" % ramp)

    return (None if errors else effective), errors


def nr3(value):
    """Return `value` in NR3 notation (scientific notation, signed exponent)."""
    return "%.3E" % value


def configuration_commands(params):
    """Return the settings, in order, as `(global_settings, function_settings)`.

    The global settings run in `CONF`. The function settings run in `HIP`,
    after `PAR`. `CBHLIM` comes before the final low limit, so that an old low
    limit cannot block the new high limit.
    """
    lower = params["lower_current_limit_a"]
    global_settings = [
        "FILT " + params["filter_mode"],
        "EXP ON",
        "M335 " + ("ON" if params["power_mode_m335"] else "OFF"),
    ]
    function_settings = [
        "PAR %d" % params["parameter_set"],
        "ACV %d" % params["voltage_v"],
        "CBHLIM " + nr3(params["upper_current_limit_a"]),
        "HLIM " + nr3(params["upper_current_limit_a"]),
        # Zero disables the lower current comparison.
        "LLIM " + nr3(0.0 if lower == "disabled" else lower),
        "DET " + params["detection_mode"],
        "TIM " + params["timing_mode"],
        "RTIM %d" % params["rise_time_s"],
        "HTIM %d" % params["hold_time_s"],
        "FTIM %d" % params["fall_time_s"],
        "RDET " + params["ramp_detection_mode"],
        "UDISP " + ("ON" if params["ramp_voltage_display"] else "OFF"),
        "IDISP " + ("ON" if params["ramp_current_display"] else "OFF"),
    ]
    return global_settings, function_settings


def cleanup(link, trace, commands):
    """Send the cleanup commands while the dialog stays synchronized.

    Report each failed step. Stop at the first failure: the service sends
    nothing blindly when framing is lost. Return True only if the instrument
    acknowledged every step. A step that was only sent is not a success.
    """
    for command in commands:
        try:
            link.command(command)
        except dxs500.CommunicationError as error:
            trace.error("cleanup step %s failed (%s): %s; output state is uncertain" % (
                command, error.kind, error))
            return False
    trace.info("cleanup completed: %s" % ", ".join(commands))
    return True


def _fail(link, trace, cause, message, commands, result=None):
    """Run the cleanup, then raise JobFailed. `result` states the outcome, if it is known."""
    trace.error(message)
    cleanup(link, trace, commands)
    raise dxs500.JobFailed(cause, message, result)


def final_verdict(link, trace, commands):
    """Read the status again and return the verdict `pass` or `fail`.

    The PASS bit counts only if the interlock is still closed, the instrument
    reports no error, and no test runs. The status byte from the end of the
    test can be stale after an interlock change.
    """
    status = dxs500.decode_status(link.query("*STB?"))
    if not status["interlock_closed"]:
        _fail(link, trace, CAUSE_INTERLOCK_OPEN, "the interlock opened after the test", commands)
    if status["instrument_error"]:
        _fail(link, trace, CAUSE_INSTRUMENT_ERROR, "the instrument reported an error after the test", commands)
    if status["test_running"]:
        _fail(link, trace, CAUSE_STATE_UNCLEAR, "a test is running again after the end", commands)
    return "pass" if status["pass_indication"] else "fail"


def check_abort(link, trace, abort, commands):
    """If the client application aborted the job, run the cleanup `commands` and raise Aborted."""
    if abort.is_set():
        trace.warning("the client application aborted the job")
        cleanup(link, trace, commands)
        raise dxs500.Aborted()


def configure(link, trace, abort, function, settings):
    """Send `SRQ`, the global settings in `CONF`, then `function` and its settings.

    `settings` is `(global_settings, function_settings)`. Before each
    command, check for an abort. The cleanup after an abort sends `QUIT` only
    inside a menu (`CONF` or the function) and always `GTL`.
    """
    global_settings, function_settings = settings
    in_menu = False
    for command in ["SRQ", "CONF"] + global_settings + ["QUIT", function] + function_settings:
        check_abort(link, trace, abort, ["QUIT", "GTL"] if in_menu else ["GTL"])
        link.command(command)
        if command in ("CONF", function):
            in_menu = True
        elif command == "QUIT":
            in_menu = False
    check_abort(link, trace, abort, ["QUIT", "GTL"])


def _check_registers(link, trace, commands):
    """Check interlock, error state, and dialog errors before `MEAS`. Return nothing or raise JobFailed."""
    status = dxs500.decode_status(link.query("*STB?"))
    event = dxs500.decode_event_register(link.query("*ESR?"))
    trace.info("status byte %d, event byte %d" % (status["raw"], event["raw"]))
    if event["dialog_error_command"] or event["dialog_error_range_or_context"]:
        _fail(link, trace, CAUSE_DIALOG_ERROR, "the instrument reported a dialog error", commands)
    if not status["interlock_closed"]:
        _fail(link, trace, CAUSE_INTERLOCK_OPEN, "the interlock is open", commands)
    if status["instrument_error"]:
        _fail(link, trace, CAUSE_INSTRUMENT_ERROR, "the instrument reports an error", commands)
    if status["test_running"]:
        _fail(link, trace, CAUSE_TEST_RUNNING_AT_START, "a test is running before MEAS", commands)


def run(link, trace, params, publish_identity, poll_interval_s, grace_s, abort):
    """Run the AC Hipot test and return its result.

    Result: `voltage_v`, `current_a`, and the test `verdict` (`pass` or `fail`).
    Raise JobFailed (cleanup done as far as possible), NotIdentified, or
    CommunicationError. The workflow sends `MEAS` exactly once and never repeats it.
    `abort` is a threading.Event. When it is set, the workflow runs the cleanup
    and raises Aborted, until the end of the test is known.
    """
    identity = dxs500.identify(link, trace)
    publish_identity(identity)
    trace.warning(FREQUENCY_NOTE)
    status = dxs500.decode_status(link.query("*STB?"))
    if status["test_running"]:
        _fail(link, trace, CAUSE_TEST_RUNNING_AT_START,
              "a test is still running at the start; state is unclear", ["STOP", "QUIT", "GTL"],
              result=STATE_UNCLEAR_RESULT)

    configure(link, trace, abort, "HIP", configuration_commands(params))
    _check_registers(link, trace, ["QUIT", "GTL"])
    check_abort(link, trace, abort, ["QUIT", "GTL"])

    link.command("MEAS")
    trace.info("MEAS sent once; the service never repeats it")
    after_start = ["STOP", "QUIT", "GTL"]
    _wait_for_end(link, trace, params, poll_interval_s, grace_s, abort, after_start)

    event = dxs500.decode_event_register(link.query("*ESR?"))
    trace.info("event byte %d" % event["raw"])
    if event["dialog_error_command"] or event["dialog_error_range_or_context"]:
        _fail(link, trace, CAUSE_DIALOG_ERROR, "the instrument reported a dialog error", after_start)

    # Read the values in the function context, before the cleanup can destroy them.
    reply = link.query("MEAS?")
    match = _MEASUREMENT.match(reply)
    if not match:
        _fail(link, trace, CAUSE_STATE_UNCLEAR,
              "malformed MEAS? reply %s" % dxs500.escape(reply), after_start)
    result = {
        "voltage_v": float(match.group(1)),
        "current_a": float(match.group(2)),
        "verdict": final_verdict(link, trace, after_start),
    }
    trace.info("measured %g V, %g A; test verdict %s" % (
        result["voltage_v"], result["current_a"], result["verdict"]))
    cleanup(link, trace, after_start)
    return result


def _wait_for_end(link, trace, params, poll_interval_s, grace_s, abort, commands):
    """Poll the status until the test has ended. Return the last status.

    XON, `Z`, and the status byte are separate evidence. A not-running status
    counts as the end only when the test was seen running or a `Z` event arrived.
    An abort stops the wait between two status reads at once and runs the cleanup.
    """
    total_s = params["rise_time_s"] + params["hold_time_s"] + params["fall_time_s"]
    deadline = time.time() + total_s + grace_s
    events_at_start = link.events
    seen_running = False
    idle_polls = 0
    while True:
        check_abort(link, trace, abort, commands)
        status = dxs500.decode_status(link.query("*STB?"))
        if not status["interlock_closed"]:
            _fail(link, trace, CAUSE_INTERLOCK_OPEN, "the interlock opened during the test", commands)
        if status["instrument_error"]:
            _fail(link, trace, CAUSE_INSTRUMENT_ERROR, "the instrument reported an error during the test", commands)
        if status["test_running"]:
            seen_running = True
            idle_polls = 0
        elif seen_running or link.events > events_at_start:
            trace.info("test ended")
            return status
        else:
            idle_polls += 1
            if idle_polls >= IDLE_POLLS_BEFORE_UNCLEAR:
                _fail(link, trace, CAUSE_STATE_UNCLEAR,
                      "the test was neither seen running nor announced by an event", commands)
        if time.time() >= deadline:
            _fail(link, trace, CAUSE_STATE_UNCLEAR, "the test did not end in time", commands)
        # Unlike time.sleep, the wait ends at once when the client application aborts.
        abort.wait(poll_interval_s)
