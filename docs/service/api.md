# HTTP API reference (version 1)

This document is for developers of the client application. The
[job lifecycle](job-lifecycle.md) tells how a job runs and ends.

## General rules

- All request and response bodies are JSON. Each response has the header
  `Content-Type: application/json`.
- All physical quantities are numbers in SI base units: V, A, ohm, s.
- The service has no authentication and no TLS. Access control is the task of
  the deployment network and of the client application.
- The client application calls the service. The service never calls the
  client application.
- Use only the methods and paths in this document. A different path returns
  404 with `{"error": "not_found"}`.

## Endpoints

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/health` | Service version, and owner and running job of each port |
| `POST /api/v1/jobs` | Start a job |
| `GET /api/v1/jobs/{id}?after=<seq>` | Read the job status and the new protocol lines |
| `POST /api/v1/jobs/{id}/abort` | Abort a job |

### `GET /api/v1/health`

Response 200, example (illustrative):

    {"version": "0.1.0", "ports": {"port-1": {"owner": "forwarding_process", "job_id": null}}}

| Field | Meaning |
| --- | --- |
| `version` | Version of the service. Log it with each job in the client application. |
| `ports.<id>.owner` | `forwarding_process` (the forwarding process runs), `service` (port takeover is done), or `unused` (nobody owns the port, for example after a failed start of the forwarding process) |
| `ports.<id>.job_id` | Id of the running job of the port, or `null` when no job runs |

### `POST /api/v1/jobs`

Request body:

| Field | Required | Meaning |
| --- | --- | --- |
| `instrument` | Yes | `dxs500` |
| `port` | Yes | A port identifier of the configuration |
| `type` | Yes | `readiness`, `ac_hipot`, or `insulation_resistance` |
| `parameters` | For `ac_hipot` and `insulation_resistance` | Object with the measurement parameters, see [AC Hipot parameters](#ac-hipot-parameters) and [insulation-resistance parameters](#insulation-resistance-parameters). The service ignores it for a readiness check. |
| `context` | No (default `{}`) | Object of string fields. The service adds each field to every log message of the job, for example the application flavor, the user, and the test record id. |

Rules for `context`:

- A name has 1 to 64 characters from `A-Z`, `a-z`, `0-9`, `_`, `.`, and `-`.
- A value is a string.
- These names are reserved: `id`, `facility`, `scope`, `measure_instrument`,
  `job_id`, `job_type`, `port`, `service_version`, `host`, `direction`, `raw`.

Example (illustrative):

    {
      "instrument": "dxs500",
      "port": "port-1",
      "type": "readiness",
      "context": {"flavor": "example", "user": "example-user", "test_record": "example-id"}
    }

Responses. The service checks in this order:

| Status | Body | When |
| --- | --- | --- |
| 503 | `{"error": "service_stopping"}` | The service stops. This check comes first: the body is not parsed, and a valid or a not valid request gets the same answer. See [service stop](job-lifecycle.md#service-stop). |
| 400 | `{"errors": [{"field": "body", ...}]}` | The body is not valid JSON or not a JSON object |
| 404 | `{"error": "not_found", "message": "unknown instrument"}` | `instrument` is not `dxs500` |
| 404 | `{"error": "not_found", "message": "unknown port"}` | `port` is not in the configuration |
| 400 | `{"errors": [...]}` | `type`, `parameters`, or `context` is not valid. The list has all errors together. |
| 409 | `{"error": "port_busy"}` | The port already has a running job |
| 202 | `{"job_id": "<id>"}` | The job started. The id is a string of 32 hexadecimal characters. |

For 503, 400, 404, and 409, the service sends nothing to the instrument and does not
change the port owner.

Each item of `errors` has:

| Field | Meaning |
| --- | --- |
| `field` | The failing field: `body`, `type`, `parameters`, `parameters.<name>`, `context`, or `context.<name>` |
| `message` | English text for the log, not for the operator |
| `cause` | Only for a blocked setting: `unverified_setting` |
| `blocker` | Only for a blocked setting: the verification item, for example `V4` |

A blocked setting is a setting whose serial contract is still a verification
blocker in the [verification register](../device/README.md#verification-register).
The service never sends a guessed value for it. A job that needs such a
setting cannot run until the blocker is resolved.

### `GET /api/v1/jobs/{id}?after=<seq>`

Returns 200 with the job status. `after` is optional (default 0). An `after`
that is not a non-negative integer returns 400 with field `after`. An unknown
id returns 404 with `{"error": "unknown_job"}`.

| Field | Meaning |
| --- | --- |
| `id` | Job id |
| `type` | Job type |
| `port` | Port identifier |
| `state` | `running`, `completed`, `failed`, or `aborted`, see [job states](#job-states) |
| `cause` | `null`, or a [cause code](#cause-codes) |
| `result` | `null` until the job ends. See [results](#results). |
| `parameters` | The effective parameters after validation, or `null` for a readiness check |
| `instrument` | The identity (`manufacturer`, `model`, `serial_number`, `firmware`) as soon as the instrument is identified, otherwise `null` |
| `lines` | The protocol lines with a sequence number greater than `after` |

Each protocol line has:

| Field | Meaning |
| --- | --- |
| `seq` | Sequence number. The first line has 1. Each next line has the next number. |
| `timestamp` | UTC time in ISO 8601 form with milliseconds, for example `2000-01-01T00:00:00.000Z` |
| `level` | `info`, `warning`, or `error` |
| `message` | English technical text. A line with a sent or received byte sequence starts with `tx: ` or `rx: `. Control characters are escaped (for example `\r`, `\n`, `\x11`), never removed. |

#### Status cursor

The status cursor is the `after` value. Start with `after=0`. Then send the
`seq` of the last line that you received. The response has only the newer
lines. Poll until `state` is not `running`. The poll interval is the choice of
the client application. A missing poll has no effect on the job.

### `POST /api/v1/jobs/{id}/abort`

The service ignores a request body. The response is 200 with the full job
status, as for `GET /api/v1/jobs/{id}?after=0`. The job can still be `running`
in this response: poll the status until the job ends. An unknown id returns 404
with `{"error": "unknown_job"}`. An abort of a job that has ended changes
nothing. The [job lifecycle](job-lifecycle.md#abort) tells what the abort does.

During a [service stop](job-lifecycle.md#service-stop), the health endpoint,
the job status, and the abort endpoint work as before until the jobs have
ended or the shutdown timeout has run out. Then the HTTP server stops.

## Job types

| Type | Task | Configures the instrument | Starts a test |
| --- | --- | --- | --- |
| `readiness` | Readiness check: `REM`, `*IDN?`, `*STB?`, `GTL` | No | No |
| `ac_hipot` | One AC Hipot test | Yes | Yes, once |
| `insulation_resistance` | One insulation-resistance measurement | Yes | Yes, once |

Every job type is a job: it does the port takeover and it counts for the one
job per port.

## Job states

| State | Meaning |
| --- | --- |
| `running` | The job runs. |
| `completed` | The job ended with a result. For a measurement job, the result has a test verdict. A failed specimen is `completed` with verdict `fail`. |
| `failed` | The job ended without a valid result. `cause` tells why. |
| `aborted` | The job was aborted. `cause` tells who requested the abort first: `aborted_by_client` or `service_stopping`. An abort is not a failure. |

`cause` is `null` for `running` and `completed`.

## Cause codes

Cause codes are stable. The client application translates them into the
operator's language.

| Cause code | State | Meaning |
| --- | --- | --- |
| `instrument_not_identified` | `failed` | The `*IDN?` reply is not a DXS500: the service sends no configuration command. For an instrument of the same command family (`SEFELEC`, an XS model), it sends only `GTL` once to give local control back. For an unknown instrument, it sends nothing more. See [job lifecycle](job-lifecycle.md). Or the reply contains bytes outside printable ASCII until the retry limit: the cleanup runs first. |
| `interlock_open` | `failed` | The safety loop (interlock) is open before, during, or after the test. |
| `instrument_error` | `failed` | The instrument reports an error before, during, or after the test. |
| `dialog_error` | `failed` | The event register reports a dialog error before `MEAS` or after the test. |
| `communication_lost` | `failed` | Timeout, incomplete or malformed reply, or stray bytes after `MEAS`; the same before `MEAS` when the retry limit is reached or the line does not become quiet; or a read or write error of the serial port. |
| `internal_error` | `failed` | An unexpected internal error of the service (a programming error), not a communication failure. If the dialog is still synchronized, the cleanup of the reached phase runs once. After `MEAS`, the `result` is `{"state_unclear": true, "message": "..."}`; before `MEAS`, it is `null`. See [job lifecycle](job-lifecycle.md#internal-error). |
| `state_unclear` | `failed` | The service cannot establish the end of the test or its result: no evidence of a running test, the test did not end in time, a test runs again after the end, or the `MEAS?` reply is not readable. Do not trust any value. |
| `test_running_at_start` | `failed` | A test runs before the service sends `MEAS`, for example after a service crash. The service starts no test. When the first `*STB?` of the job finds the test, the service sends `STOP`, `QUIT`, `GTL`, and the `result` is `{"state_unclear": true, "message": "..."}`. |
| `port_unavailable` | `failed` | The port takeover failed: the forwarding process of the port still runs after the stop, or the serial port does not open. The service sent nothing to the instrument. |
| `aborted_by_client` | `aborted` | The client application aborted the job. |
| `service_stopping` | `aborted` | The service stop aborted the job, for example at a host shutdown. See [service stop](job-lifecycle.md#service-stop). |

A blocked setting has the cause `unverified_setting` only in a 400 response.
It is never a job cause.

## Results

| Type | Result fields |
| --- | --- |
| `readiness` | `identity`: `manufacturer`, `model`, `serial_number`, `firmware`. `status`: the decoded status byte, see below. |
| `ac_hipot` | `voltage_v` (measured voltage, V), `current_a` (measured current, A), `verdict` (`pass` or `fail`) |
| `insulation_resistance` | `resistance_ohm` (measured resistance, ohm), `verdict` (`pass` or `fail`) |

The decoded status byte has `raw` (the byte as a number) and one flag per bit:
`interlock_closed`, `instrument_error`, `test_running`, `pass_indication`,
`esr_summary`, `stb_summary`. The meaning of the bits is in
[status and errors](../device/status-and-errors.md). A readiness check reports
`test_running`, but it does not stop a running test.

The measured value and the test verdict are separate fields. The verdict comes
from the status byte of the instrument after the test, not from the measured
value.

## AC Hipot parameters

Type `ac_hipot`. All parameters are required. The service rejects any other
name.

| Parameter | Rule |
| --- | --- |
| `parameter_set` | Integer 0-9. The client application reserves one parameter set for automated jobs. |
| `voltage_v` | Whole volts, 100-5000 |
| `upper_current_limit_a` | 0.0001-0.0999 A, multiple of 0.0001 A |
| `lower_current_limit_a` | Number below the upper limit (same range and step), or `"disabled"` (sent as `LLIM` 0) |
| `detection_mode` | `I`, `FI`, `I+DELTA`, `FI+DELTA`, `DELTA`. `OFF` is rejected. |
| `timing_mode` | `AUT` or `UDIV2`. The untimed mode `FAIL` is rejected. |
| `rise_time_s`, `fall_time_s` | Whole seconds, 0-999 |
| `hold_time_s` | Whole seconds, 1-999 |
| `filter_mode` | `NOR`, `CAP`, `RHT` |
| `power_mode_m335` | `true` or `false` |
| `ramp_detection_mode` | `OFF` or a detection mode. `I` and `I+DELTA` need `ramp_current_display` `true` and rise and fall times of at least 2 s. |
| `ramp_voltage_display`, `ramp_current_display` | `true` or `false` |

Blocked settings (`unverified_setting`):

- voltages from 10 V to below 100 V, and currents above 0.0999 A up to
  0.110 A (V4);
- a lower current limit that is not a multiple of 0.0001 A (V4);
- fractional rise, hold, or fall times (V6);
- `delta_current_threshold_a` of the detection modes with `DELTA`, and
  `ramp_current_limit_a` and `ramp_delta_current_threshold_a` of the ramp
  detection modes that need them (V7). A job with such a mode cannot run yet.

## Insulation-resistance parameters

Type `insulation_resistance`. All parameters are required. The service rejects
any other name.

| Parameter | Rule |
| --- | --- |
| `parameter_set` | Integer 0-9. The client application reserves one parameter set for automated jobs. |
| `voltage_v` | Whole volts, 10-500 (standard instrument, without option XS-26) |
| `lower_resistance_limit_ohm` | 50 kohm-200 Gohm. With `filter_mode` `CAP`, at least 1 Mohm. |
| `upper_resistance_limit_ohm` | Number above the lower limit, from 50 kohm up to below 200 Gohm, or `"disabled"` (sent as the maximum threshold 200 Gohm, which disables the comparison) |
| `rise_time_s`, `fall_time_s` | Whole seconds, 1-999 |
| `hold_time_s` | Whole seconds, 1-999. 0 (continuous measurement) is rejected: the job would not end on its own. |
| `filter_mode` | `NOR` or `CAP` |

Blocked settings (`unverified_setting`):

- a lower limit below 50 kohm, including 0 (V5);
- fractional rise, hold, or fall times, or rise and fall times below 1 s (V6).
