# -*- coding: utf-8 -*-
"""Insulation-resistance measurement: parameter validation and the workflow.

The workflow follows docs/device/insulation-resistance.md. All parameters are
SI base units (V, ohm, s). A setting whose serial contract is a verification
blocker (V5, V6 in docs/device/README.md) never gets a guessed value:
`validate` reports it with the cause `unverified_setting`.

The status checks and the cleanup are shared with the AC Hipot workflow. They
do not depend on the function.
"""
from __future__ import print_function

import re

from dxs500service import ac_hipot, dxs500

CAUSE_UNVERIFIED_SETTING = ac_hipot.CAUSE_UNVERIFIED_SETTING
CAUSE_STATE_UNCLEAR = ac_hipot.CAUSE_STATE_UNCLEAR
CAUSE_DIALOG_ERROR = ac_hipot.CAUSE_DIALOG_ERROR
CAUSE_TEST_RUNNING_AT_START = ac_hipot.CAUSE_TEST_RUNNING_AT_START

# `CAP` stabilizes capacitive insulation readings. `NOR` is the normal mode.
FILTER_MODES = ("NOR", "CAP")
PARAMETER_SETS = range(0, 10)
# Standard DXS500 without options XS-20 and XS-26 (M pp. 22, 50).
VOLTAGE_V = (10, 500)
# Threshold setting range. It is not the valid measurement range (M pp. 23, 50).
THRESHOLD_MIN_OHM = 50e3
THRESHOLD_MAX_OHM = 200e9
# The filter `CAP` measures from 1 Mohm (M p. 125).
CAP_THRESHOLD_MIN_OHM = 1e6
# Rise and fall times are whole seconds from 1 s. Shorter local settings are V6.
RISE_FALL_S = (1, 999)
HOLD_S = (1, 999)

_MEASUREMENT = re.compile(r"^OHM\s+([-+]?[0-9.]+(?:[eE][-+]?[0-9]+)?)$")

_KNOWN = ("parameter_set", "voltage_v", "lower_resistance_limit_ohm", "upper_resistance_limit_ohm",
          "rise_time_s", "hold_time_s", "fall_time_s", "filter_mode")


def validate(parameters):
    """Check the `insulation_resistance` parameters.

    Return `(effective, errors)`. `effective` is the normalized parameter
    object. Each error has `field` and `message`. An error with the cause
    `unverified_setting` also has `blocker` (the verification item).
    """
    if not isinstance(parameters, dict):
        return None, [{"field": "parameters", "message": "must be an object"}]
    errors = []
    effective = {}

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

    for name in sorted(parameters):
        if name not in _KNOWN:
            error(name, "is not a known parameter")

    if present("parameter_set"):
        value = parameters["parameter_set"]
        if not ac_hipot._is_whole(value) or int(value) not in PARAMETER_SETS:
            error("parameter_set", "must be an integer from 0 to 9")
        else:
            effective["parameter_set"] = int(value)

    if present("voltage_v"):
        value = parameters["voltage_v"]
        if not ac_hipot._is_whole(value):
            error("voltage_v", "must be a whole number of volts")
        elif value < VOLTAGE_V[0] or value > VOLTAGE_V[1]:
            error("voltage_v", "must be from %d V to %d V" % VOLTAGE_V)
        else:
            effective["voltage_v"] = int(value)

    filter_mode = None
    if present("filter_mode"):
        value = parameters["filter_mode"]
        if not isinstance(value, basestring) or value not in FILTER_MODES:
            error("filter_mode", "must be one of: %s" % ", ".join(FILTER_MODES))
        else:
            filter_mode = value
            effective["filter_mode"] = value

    lower = None
    if present("lower_resistance_limit_ohm"):
        value = parameters["lower_resistance_limit_ohm"]
        minimum = CAP_THRESHOLD_MIN_OHM if filter_mode == "CAP" else THRESHOLD_MIN_OHM
        if not ac_hipot._is_number(value):
            error("lower_resistance_limit_ohm", "must be a number of ohms")
        elif value < 0 or value > THRESHOLD_MAX_OHM:
            error("lower_resistance_limit_ohm", "must be from %g ohm to %g ohm" % (minimum, THRESHOLD_MAX_OHM))
        elif value < THRESHOLD_MIN_OHM:
            blocked("lower_resistance_limit_ohm", "V5",
                    "lower limits below %g ohm are not verified" % THRESHOLD_MIN_OHM)
        elif value < minimum:
            error("lower_resistance_limit_ohm", "must be at least %g ohm with filter mode CAP" % minimum)
        else:
            lower = float(value)
            effective["lower_resistance_limit_ohm"] = lower

    if present("upper_resistance_limit_ohm"):
        value = parameters["upper_resistance_limit_ohm"]
        if value == "disabled":
            effective["upper_resistance_limit_ohm"] = "disabled"
        elif not ac_hipot._is_number(value):
            error("upper_resistance_limit_ohm", 'must be a number of ohms or "disabled"')
        elif value < THRESHOLD_MIN_OHM or value >= THRESHOLD_MAX_OHM:
            # The maximum setting disables the comparison, so a number must stay below it.
            error("upper_resistance_limit_ohm",
                  'must be from %g ohm up to below %g ohm, or "disabled"' % (THRESHOLD_MIN_OHM, THRESHOLD_MAX_OHM))
        elif lower is not None and value <= lower:
            error("upper_resistance_limit_ohm", "must be above the lower resistance limit")
        else:
            effective["upper_resistance_limit_ohm"] = float(value)

    for field, low_high in (("rise_time_s", RISE_FALL_S), ("hold_time_s", HOLD_S), ("fall_time_s", RISE_FALL_S)):
        if not present(field):
            continue
        value = parameters[field]
        if not ac_hipot._is_number(value):
            error(field, "must be a number of seconds")
        elif field == "hold_time_s" and value == 0:
            error(field, "0 (continuous measurement) is not allowed: a job needs a finite hold time")
        elif value < 0 or value > low_high[1]:
            error(field, "must be from %d s to %d s" % low_high)
        elif not ac_hipot._is_whole(value) or value < low_high[0]:
            blocked(field, "V6", "fractional times and V/s rates are not verified; use whole seconds from %d s"
                    % low_high[0])
        else:
            effective[field] = int(value)

    return (None if errors else effective), errors


def configuration_commands(params):
    """Return the settings, in order, as `(global_settings, function_settings)`.

    The global settings run in `CONF`. The function settings run in `MEG`,
    after `PAR`. `CBHLIM` comes before the final low limit, so that an old low
    limit cannot block the new high limit.
    """
    upper = params["upper_resistance_limit_ohm"]
    global_settings = ["FILT " + params["filter_mode"]]
    function_settings = [
        "PAR %d" % params["parameter_set"],
        "DCV %d" % params["voltage_v"],
        # The maximum threshold disables the upper comparison.
        "CBHLIM " + ac_hipot.nr3(THRESHOLD_MAX_OHM if upper == "disabled" else upper),
        "HLIM " + ac_hipot.nr3(THRESHOLD_MAX_OHM if upper == "disabled" else upper),
        "LLIM " + ac_hipot.nr3(params["lower_resistance_limit_ohm"]),
        "RTIM %d" % params["rise_time_s"],
        "HTIM %d" % params["hold_time_s"],
        "FTIM %d" % params["fall_time_s"],
    ]
    return global_settings, function_settings


def run(link, trace, params, publish_identity, poll_interval_s, grace_s, abort):
    """Run the insulation-resistance measurement and return its result.

    Result: `resistance_ohm` and the test `verdict` (`pass` or `fail`).
    Raise JobFailed (cleanup done as far as possible), NotIdentified, or
    CommunicationError. The workflow sends `MEAS` exactly once and never repeats it.
    `abort` is a threading.Event. When it is set, the workflow ends the job with the
    cause `aborted_by_client`, until the end of the test is known.
    """
    identity = dxs500.identify(link, trace)
    publish_identity(identity)
    status = dxs500.decode_status(link.query("*STB?"))
    if status["test_running"]:
        ac_hipot._fail(link, trace, CAUSE_TEST_RUNNING_AT_START,
                       "a test is still running at the start; state is unclear", ["STOP", "QUIT", "GTL"],
                       result=ac_hipot.STATE_UNCLEAR_RESULT)

    ac_hipot.check_abort(link, trace, abort, ["GTL"])
    link.command("SRQ")
    global_settings, function_settings = configuration_commands(params)
    link.command("CONF")
    for command in global_settings:
        link.command(command)
    link.command("QUIT")
    link.command("MEG")
    for command in function_settings:
        link.command(command)

    ac_hipot._check_registers(link, trace, ["QUIT", "GTL"])
    ac_hipot.check_abort(link, trace, abort, ["QUIT", "GTL"])

    link.command("MEAS")
    trace.info("MEAS sent once; the service never repeats it")
    after_start = ["STOP", "QUIT", "GTL"]
    ac_hipot._wait_for_end(link, trace, params, poll_interval_s, grace_s, abort, after_start)

    event = dxs500.decode_event_register(link.query("*ESR?"))
    trace.info("event byte %d" % event["raw"])
    if event["dialog_error_command"] or event["dialog_error_range_or_context"]:
        ac_hipot._fail(link, trace, CAUSE_DIALOG_ERROR, "the instrument reported a dialog error", after_start)

    # Read the value in the function context, before the cleanup can destroy it.
    reply = link.query("MEAS?")
    match = _MEASUREMENT.match(reply)
    if not match:
        ac_hipot._fail(link, trace, CAUSE_STATE_UNCLEAR,
                       "malformed MEAS? reply %s" % dxs500.escape(reply), after_start)
    result = {
        "resistance_ohm": float(match.group(1)),
        "verdict": ac_hipot.final_verdict(link, trace, after_start),
    }
    trace.info("measured %g ohm; test verdict %s" % (result["resistance_ohm"], result["verdict"]))
    ac_hipot.cleanup(link, trace, after_start)
    return result
