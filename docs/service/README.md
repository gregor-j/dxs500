# Job service

The job service runs on the instrument host. It starts the forwarding process
of each configured port, supervises them, and reports the port state over HTTP.
This version runs the readiness check, the AC Hipot test (`ac_hipot`), and the
insulation-resistance measurement (`insulation_resistance`) of the
DXS500. The client application can abort a running job.
The service sends nothing to an instrument on its own, also after a restart.

Runtime: Python 2.7.16, pyserial 3.4, and the standard library only. Code must
not use Python 3 syntax.

## Configuration

One JSON file defines all deployment values. The repository contains only
[`config.example.json`](../../config.example.json) with placeholders.

| Key | Meaning |
| --- | --- |
| `ports.<id>.device` | Local serial device of the port |
| `ports.<id>.line` | `baudrate`, `bytesize`, `parity`, `stopbits` |
| `ports.<id>.forwarding` | `start` and `stop`: forwarding command as a list of strings |
| `http` | `host` and `port` to listen on |
| `gelf` | `host`, `port`, and `facility` of the central log server |
| `limits` | `max_retries` (how often a failed step before `MEAS` is repeated, 0-100; see [Bounded retry](#bounded-retry-before-meas)), `command_timeout_s`, `job_timeout_s`, `supervise_interval_s`, optional `status_poll_interval_s` (seconds between status reads while a test runs; default 0.5), and optional `quiet_period_s` (seconds without a byte after which the dialog is synchronized again, above 0 up to 10; default 0.2; provisional until V1 is verified) |

A missing or invalid file stops the start-up. The service logs the cause to
standard error (and to GELF when the file gives a GELF setting) and exits with
code 2.

## Start

    ./start-service.sh /path/to/config.json

The script runs the service in a supervisor loop. It restarts the service after
a crash (after `DXS500_RESTART_DELAY` seconds, default 2) and passes the restart
count to the service. A clean stop or a configuration error ends the loop.
After a restart, the service stops each stale forwarding process, starts it
again, and logs `service restart`.

The stop command runs before the start because a crashed service can leave its
forwarding process running. The stop command cleans up that stale forwarder. It
sends nothing to an instrument. A clean stop of the service also stops the
forwarding processes it started.

## HTTP API

`GET /api/v1/health` returns the service version and, for each port, the owner
(`forwarding_process`, `service`, or `unused`) and the current job id:

    {"version": "0.1.0", "ports": {"port-1": {"owner": "forwarding_process", "job_id": null}}}

`POST /api/v1/jobs` starts a job. The body has `instrument` (`dxs500`), `port`
(a configured port identifier), `type` (`readiness`, `ac_hipot`, or `insulation_resistance`), `parameters` (for `ac_hipot` and `insulation_resistance`), and `context` (an object
of string fields). Responses:

| Status | Meaning |
| --- | --- |
| 202 | `{"job_id": "..."}` |
| 400 | `{"errors": [{"field": ..., "message": ...}]}`; nothing was sent to the instrument |
| 404 | Unknown instrument or port; nothing was sent |
| 409 | The port already has a running job |

The `context` names `id`, `facility`, `scope`, `measure_instrument`, `job_id`,
`job_type`, `port`, `service_version`, `host`, `direction`, and `raw` are
reserved.

`GET /api/v1/jobs/{id}?after=<seq>` returns `id`, `type`, `port`, `state`
(`running`, `completed`, `failed`, `aborted`), `cause`, `result`, `parameters`,
`instrument` (the identity), and `lines`: the protocol lines with a sequence
number greater than `after` (default 0). Each line has `seq`, `timestamp`
(UTC), `level`, and an English `message`. An unknown id returns 404. The last
job of a port stays available until the next job starts on that port.

`POST /api/v1/jobs/{id}/abort` aborts a job, for example when the operator
pushes the abort button or closes the window of the client application. The
service does not read a request body. The response is 200 with the current job
status, as for `GET /api/v1/jobs/{id}`. The job can still be `running`: poll its
status until it ends. An unknown id returns 404. Abort on a job that has ended
changes nothing and returns its status.

The abort has an effect on a measurement job until the service knows the end of
the test:

- Before `MEAS`, the service checks for an abort before each configuration
  command. It sends no further setting and no `MEAS`. It sends `QUIT` only
  inside a menu (`CONF`, `HIP`, or `MEG`), then `GTL`.
- After `MEAS`, the service sends `STOP` at once, also within the
  `status_poll_interval_s` wait. Then it sends `QUIT` and `GTL`.

The protocol records the abort request before `STOP`. The job ends `aborted`
with the cause `aborted_by_client`. An abort is not a failure. The service
reports each failed cleanup step, as after an error. When the end of the test is
known before the abort, the job ends normally with its result, and the protocol
records that the abort was ignored. A readiness check always runs to its end;
the protocol records that the abort was ignored.

Without an abort, a job runs to its end, also when the client application stops
reading the job status. There is no heartbeat timeout.

The result of a readiness check has the `identity` (`manufacturer`, `model`,
`serial_number`, `firmware`) and the decoded `status` byte (`raw` and one flag
per STB bit).

Cause codes of this version: `instrument_not_identified` (the reply of `*IDN?`
is not a DXS500, and the service sends nothing more; or the reply stays garbled
until the retry limit, and the cleanup runs first), `communication_lost`
(timeout, incomplete or malformed reply, or stray traffic after `MEAS`, or
before `MEAS` when the retry limit is reached; the service sends nothing
blindly afterwards), and `port_unavailable` (the serial port does not open).

## Bounded retry before `MEAS`

Every step before `MEAS` (also each step of a readiness check) is repeated up
to `limits.max_retries` times after a timeout, an incomplete or malformed
reply, or stray bytes. Before each repetition, the service reads and logs all
pending bytes until no byte arrives for `limits.quiet_period_s`; only then is
the dialog synchronized again. The quiet period is a provisional rule until V1
is verified. The protocol has one line for each failed attempt, for the new
synchronization, and for each repetition.

If the line is not quiet within `command_timeout_s` plus the quiet period, the
job ends with `communication_lost` and the service sends nothing more. When
the retry limit is reached, the cleanup runs first, then the job ends with
`communication_lost`. The cleanup is `QUIT` inside a menu or after a failed
context command (`CONF`, `HIP`, `MEG`), then `GTL`. A cleanup step is never
repeated. If the `*IDN?` reply is still garbled (bytes outside printable
ASCII) at the limit, the job ends with `instrument_not_identified` instead.

If the client application aborts a measurement job during a retry, the
service does not repeat the step. It runs the same cleanup and ends the job
`aborted` with `aborted_by_client`.

`MEAS` and every step after `MEAS` are never repeated. The rules and the open
blockers V1 and V3 are in
[safety and recovery](../device/safety-and-recovery.md#bounded-retry-before-meas).

## AC Hipot job

Type `ac_hipot`. All values are SI base units. The service validates the
`parameters` before it sends any byte. It returns 400 with the list of all
errors, and each error has `field` and `message`.

| Parameter | Rule |
| --- | --- |
| `parameter_set` | Integer 0-9. Reserved for automated jobs by the client application. |
| `voltage_v` | Whole volts, 100-5000 |
| `upper_current_limit_a` | 0.0001-0.0999 A, multiple of 0.0001 A |
| `lower_current_limit_a` | Number below the upper limit (same range), or `"disabled"` (sent as `LLIM` 0) |
| `detection_mode` | `I`, `FI`, `I+DELTA`, `FI+DELTA`, `DELTA`. `OFF` is rejected. |
| `timing_mode` | `AUT` or `UDIV2`. The untimed mode `FAIL` is rejected. |
| `rise_time_s`, `fall_time_s` | Whole seconds, 0-999 |
| `hold_time_s` | Whole seconds, 1-999 |
| `filter_mode` | `NOR`, `CAP`, `RHT` |
| `power_mode_m335` | `true` or `false` |
| `ramp_detection_mode` | `OFF` or a detection mode. `I` and `I+DELTA` need `ramp_current_display` true and rise and fall times of at least 2 s. |
| `ramp_voltage_display`, `ramp_current_display` | `true` or `false` |

All parameters are required. The service rejects any other name.

A setting whose serial contract is a verification blocker (V4-V7 in
[the device documents](device/README.md#verification-register)) never gets a
guessed value. The service returns 400, and the error has `cause`
`unverified_setting` and `blocker` (for example `V4`). This applies to:

- voltages below 100 V and currents above 99.9 mA (V4);
- a lower limit that is not a multiple of 0.1 mA (V4);
- fractional rise, hold, or fall times (V6);
- the Delta-I threshold of detection modes with `DELTA`, and the ramp
  thresholds (`ramp_current_limit_a`, `ramp_delta_current_threshold_a`) of ramp
  detection modes that need them (V7). A job with such a mode cannot run yet.

Workflow: `REM`, `*IDN?`, `*STB?` (a running test is stopped, and the job ends
with `test_running_at_start`), `SRQ`, `CONF` with `FILT`, `EXP ON`, `M335`,
`QUIT`, `HIP`, `PAR`, `ACV`, `CBHLIM`, `HLIM`, `LLIM`, `DET`, `TIM`, `RTIM`,
`HTIM`, `FTIM`, `RDET`, `UDISP`, `IDISP`. Then `*STB?` and `*ESR?` check
interlock, instrument error, and dialog errors. Then the service sends `MEAS`
once and never repeats it. It reads `*STB?` every `status_poll_interval_s`.
A not-running status ends the test when the test was seen running or a `Z`
event arrived. Otherwise, after three reads, the job ends with
`state_unclear`. Then `*ESR?`, `MEAS?`, and the cleanup `STOP`, `QUIT`, `GTL`.

The result has `voltage_v`, `current_a`, and `verdict` (`pass` or `fail`). A
failed specimen is a `completed` job with verdict `fail`. The job status has the
effective `parameters`. The protocol records that the mains frequency was not
set or checked.

More cause codes: `interlock_open`, `instrument_error`, `dialog_error`,
`state_unclear` (no valid test evidence, or `MEAS?` not readable),
`test_running_at_start`, and `aborted_by_client` (the job state is `aborted`). After an error, the service runs the cleanup as long as
the dialog is synchronized. It reports each failed cleanup step. The job
ends when the test has not ended `job_timeout_s` seconds after the planned
rise, hold, and fall times.

## Insulation-resistance job

Type `insulation_resistance`. All values are SI base units. Validation works as
for `ac_hipot`: the service returns 400 with all errors before it sends any byte.

| Parameter | Rule |
| --- | --- |
| `parameter_set` | Integer 0-9. Reserved for automated jobs by the client application. |
| `voltage_v` | Whole volts, 10-500 (standard instrument, without option XS-26) |
| `lower_resistance_limit_ohm` | 50 kohm-200 Gohm. With `filter_mode` `CAP`, at least 1 Mohm. |
| `upper_resistance_limit_ohm` | Number above the lower limit, from 50 kohm up to below 200 Gohm, or `"disabled"` (sent as the maximum threshold 200 Gohm, which disables the comparison) |
| `rise_time_s`, `fall_time_s` | Whole seconds, 1-999 |
| `hold_time_s` | Whole seconds, 1-999. 0 (continuous measurement) is rejected: the job would not end on its own. |
| `filter_mode` | `NOR` or `CAP` |

All parameters are required. The service rejects any other name. A setting
that is blocked by V5 or V6 gets the cause `unverified_setting` and is never
guessed:

- a lower limit below 50 kohm, including 0 (V5);
- fractional or V/s rise, hold, or fall times (V6).

Workflow: `REM`, `*IDN?`, `*STB?` (a running test is stopped, and the job ends
with `test_running_at_start`), `SRQ`, `CONF` with `FILT`, `QUIT`, `MEG`, `PAR`,
`DCV`, `CBHLIM`, `HLIM`, `LLIM`, `RTIM`, `HTIM`, `FTIM`. Then `*STB?` and
`*ESR?`, `MEAS` once (never repeated), status polling, `*ESR?`, `MEAS?`, and the
cleanup `STOP`, `QUIT`, `GTL`. Status handling and the other cause codes are
the same as for `ac_hipot`.

The result has `resistance_ohm` and `verdict` (`pass` or `fail`). A failed
specimen is a `completed` job with verdict `fail`.

## Port takeover

When the first job for a port arrives, the service stops the forwarding process
of that port and opens the serial port exclusively. It keeps the port until it
stops. The forwarding processes of other ports stay untouched. The health
endpoint shows the owner `service` for a taken-over port. The supervision does
not restart the forwarding process of such a port.

## Serial framing

The service handles the LF end of messages, the XON acknowledgement, the
CR end of query replies, and the asynchronous `Z` event as separate evidence.
The unverified framing details (V1) are in the `Framing` class of
`dxs500service/dxs500.py`. The XON byte is not used as flow control.

Other paths return `404` with `{"error": "not_found"}`.

## Logging

The service sends GELF 1.1 messages over UDP for `service start`,
`service stop`, `service crash`, `service restart`, and `port takeover`. Each
protocol line of a job is also a GELF message. It carries `_measure_instrument`,
`_job_id`, `_job_type`, `_port`, and every field of the job `context`. Each
sent and received byte is a protocol line with `_direction` (`tx` or `rx`);
control characters are escaped, never stripped. Each message has the
configured facility, `_scope=measure_instruments`, `_service_version`, and the
host name. The service also writes each event to standard error.

## Test

The tests start the service in the same process. They use only HTTP, a local
UDP receiver for GELF, a fake forwarding-process controller, and a scriptable
DXS500 simulator (`tests/simulator.py`) in place of the serial port. The
simulator scenarios are illustrative: they follow `docs/device/`. Docker is the
only host requirement:

    tests/run.sh

Set `CA_CERT_FILE`, `HTTP_PROXY`, and `HTTPS_PROXY` when the host needs them.
