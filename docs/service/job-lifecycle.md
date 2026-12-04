# Job lifecycle

This document tells how a job runs, how long its status stays available, and
what happens after an abort, an error, a service stop, or a service restart. The fields and
codes are in the [API reference](api.md).

## One job per port

A port has at most one running job. A readiness check also counts as a job.
A second job for the same port returns 409 while the first job runs. Jobs on
different ports run at the same time.

The first job of a port does the [port takeover](#port-takeover). Every job,
also a readiness check, identifies the instrument with `REM` and `*IDN?` before
it sends anything else. If the reply is not a DXS500, the job ends `failed`
with `instrument_not_identified`. The service sends no configuration command.
What it sends next depends on the reply:

- **Same-family instrument.** The reply has exactly four comma-separated
  fields, field 1 contains `SEFELEC`, and field 2 matches `^[A-Z]*XS[0-9]*`
  (for example `SEFELEC,SXS16,0001,V1.00`). Both checks ignore case and
  surrounding whitespace. The instrument is in remote mode, and it knows `GTL`.
  The service sends `GTL` once as a cleanup step to give local control back.
  The protocol records the decision (`same-family instrument: giving local
  control back with GTL`) and the cleanup output. A failed `GTL` (timeout,
  malformed reply, port error) is not repeated and does not change the cause.
  The protocol then also records `return to local control not confirmed`.
- **Unknown instrument.** Every other reply. Its command set is not known, so
  the service sends nothing more. The instrument can stay in remote mode. The
  protocol records `unknown instrument: local control not given back, nothing
  more is sent`.

An abort before this decision ends the job `aborted` as usual.

## Result retention

The service keeps jobs in memory only.

- The status, the result, and the protocol of the last job of a port stay
  available after the job ends.
- When the next job starts on the same port, the earlier job is deleted. Its
  id then returns 404. A job on another port has no effect.
- After a service stop or restart, all job ids return 404.

Thus the client application can collect the result of a job that ended while
its view did not update, until the next job on that port starts.

## No heartbeat

A job runs to its end unless an [abort](#abort) arrives. Missing status polls,
a closed connection, or a network interruption between the client application
and the service do not stop a job.

## Port takeover

When the first job for a port arrives, the service:

1. runs the stop command of the port's forwarding process, if the forwarding
   process owns the port. Then it ends the forwarding process that it started
   itself, if that process still runs;
2. makes sure that its forwarding process no longer runs;
3. opens the serial port exclusively with the configured line settings;
4. records `port takeover` in the protocol and in the log.

The service keeps the port until the service stops. The health endpoint then
shows the owner `service`. The service does not start the forwarding process
of that port again while it runs. The forwarding processes of other ports stay
untouched. A port that no job asks for is never opened by the service.

A failed stop command is a warning in the protocol and in the log
(`forwarding process stop failed`). It does not stop the takeover if the
forwarding process has ended.

The service never opens a serial port while the forwarding process that it
started itself still runs: two readers on one serial port take each other's
bytes. The service cannot see a forwarding process that a crashed service left
behind; only the stop command can end it. If the forwarding process still runs
after the stop, the job ends with `port_unavailable` and the service sends
nothing to the instrument. The protocol and the log
(`port takeover failed`) tell the reason. The forwarding process keeps the
port, supervision continues, and the next job for the port tries the takeover
again.

If the serial port does not open, the job ends with `port_unavailable`. The
port is then `unused`, and supervision starts the forwarding process again.

## Workflows

The service sends each step, waits for its acknowledgement (XON) and, for a
query, its reply. The serial details are in
[serial communication](../device/serial-communication.md).

### Readiness check

`REM`, `*IDN?`, `*STB?`, `GTL`. It configures nothing and starts no test.
The result is the identity and the decoded status byte.

### Measurement job (`ac_hipot`, `insulation_resistance`)

1. `REM`, `*IDN?`, `*STB?`. If a test is running, the service sends `STOP`,
   `QUIT`, `GTL`. The job ends with `test_running_at_start`. The service
   starts no test.
2. `SRQ`, `CONF`, the global settings, `QUIT`.
   - `ac_hipot`: `FILT`, `EXP ON`, `M335`.
   - `insulation_resistance`: `FILT`.
3. The function and its settings. `CBHLIM` comes before the final low limit.
   - `ac_hipot`: `HIP`, `PAR`, `ACV`, `CBHLIM`, `HLIM`, `LLIM`, `DET`, `TIM`,
     `RTIM`, `HTIM`, `FTIM`, `RDET`, `UDISP`, `IDISP`.
   - `insulation_resistance`: `MEG`, `PAR`, `DCV`, `CBHLIM`, `HLIM`, `LLIM`,
     `RTIM`, `HTIM`, `FTIM`.
4. `*STB?` and `*ESR?`. A dialog error, an open interlock, an instrument
   error, or a running test ends the job (`dialog_error`, `interlock_open`,
   `instrument_error`, `test_running_at_start`) with the cleanup `QUIT`, `GTL`.
   No `MEAS` is sent.
5. `MEAS`, exactly once. The service never repeats it.
6. `*STB?` every `limits.status_poll_interval_s` seconds. An open interlock or
   an instrument error ends the job. A not-running status ends the test only
   when the test was seen running or a `Z` event arrived. After three
   not-running reads without such evidence, the job ends with `state_unclear`.
   If the test has not ended `limits.job_timeout_s` seconds after the planned
   rise, hold, and fall times, the job ends with `state_unclear`.
7. `*ESR?`, then `MEAS?` while still in the function context.
8. `*STB?` again for the test verdict. The verdict counts only if the
   interlock is closed, no error is reported, and no test runs.
9. The cleanup `STOP`, `QUIT`, `GTL`.

Every `ac_hipot` protocol records that the mains frequency was not set or
checked. The frequency cannot be set over the serial interface.

The detailed device workflows are in [AC Hipot](../device/hipot.md) and
[insulation resistance](../device/insulation-resistance.md).

## Bounded retry before `MEAS`

Every step before `MEAS`, also each step of a readiness check, can be repeated
up to `limits.max_retries` times after a timeout, an incomplete or malformed
reply, or stray bytes. Before each repetition, the service reads and logs all
pending bytes until no byte arrives for `limits.quiet_period_s`. Only then is
the dialog synchronized again (resynchronization). The quiet period is a
provisional rule until V1 is verified. The protocol has one line for each
failed attempt, for the resynchronization, and for each repetition. A read or
write error of the serial port is never repeated.

- If the line does not become quiet within `limits.command_timeout_s` plus the
  quiet period, the job ends with `communication_lost`. The service sends
  nothing more.
- When the retry limit is reached, the cleanup runs first. Then the job ends
  with `communication_lost`, or with `instrument_not_identified` if the
  `*IDN?` reply still contains bytes outside printable ASCII.

`MEAS` and every step after it are never repeated. The rules and the open
blockers are in
[safety and recovery](../device/safety-and-recovery.md#bounded-retry-before-meas).

## Errors and cleanup

After an error, the service runs the cleanup while the dialog stays
synchronized.

| Position of the error | Cleanup |
| --- | --- |
| Before `CONF` (remote mode only) | `GTL` |
| Inside a menu (`CONF`, `HIP`, `MEG`), or after a failed menu command | `QUIT`, `GTL` |
| After `MEAS` | `STOP`, `QUIT`, `GTL` |

After `MEAS`, a reply to `*STB?` (status polling or test verdict) or to
`*ESR?` can arrive complete, but in a format that the service cannot decode.
The dialog then stays synchronized. The service runs the cleanup `STOP`,
`QUIT`, `GTL`, and the job ends with `communication_lost`. A malformed `MEAS?`
reply also runs the cleanup, and the job ends with `state_unclear`. The
service does not repeat the query.

A cleanup step is never repeated. The protocol reports each failed cleanup
step, and the cleanup stops at the first failure. If framing is lost (for
example after a timeout after `MEAS`), the service sends nothing more. It does
not send blindly. The job then ends with `communication_lost` or
`state_unclear`, and the instrument state is uncertain. Follow the
manufacturer's procedures at the instrument.

## Internal error

An internal error is an unexpected exception of the service, for example a
programming error. It is not a communication failure. The job ends `failed`
with the cause `internal_error`, also when an abort was requested at the same
time.

The service derives the reached phase from the last sent command, because a
command without acknowledgement can still have taken effect. It runs the
cleanup of that phase once and never sends a step again that it already sent:

| Last sent command | Cleanup |
| --- | --- |
| None, or `REM` | `GTL` |
| `CONF`, `HIP`, `MEG` (and each setting in the menu) | `QUIT`, `GTL` |
| `QUIT` | `GTL` |
| `MEAS` (and each query after it) | `STOP`, `QUIT`, `GTL` |
| `STOP` | `QUIT`, `GTL` |
| `GTL` | Nothing |

The protocol reports each failed cleanup step, as after other errors. If the
internal error interrupted an exchange (a command was sent, but its
acknowledgement or reply was not read completely), or if framing is lost, the
dialog is not synchronized. The service then sends nothing and the protocol
says so. `MEAS` is never repeated.

After `MEAS`, the `result` is always
`{"state_unclear": true, "message": "an internal error occurred after MEAS; the test state is unclear"}`,
whatever the cleanup did. The service returns no partial values. Before
`MEAS`, the `result` is `null`.

The protocol line of the internal error is short. The service sends the full
traceback as the GELF message `job crash` in `full_message`. An internal error
in the cleanup itself stops the cleanup, with one more short protocol line and
`job crash` message; there is no second cleanup attempt. An internal error
before the serial dialog exists ends the job `internal_error` and sends
nothing.

## Abort

`POST /api/v1/jobs/{id}/abort` asks the service to abort the job. For a running
measurement job, the protocol records the request before the service sends
anything for it. The effect depends on the position of the job:

| Position | Effect |
| --- | --- |
| Readiness check | No effect. The check runs to its end. The protocol records that the abort was ignored. |
| Measurement job, before `MEAS` | The service checks for an abort before each configuration command. It sends no further setting and no `MEAS`. It sends `QUIT` only inside a menu, then `GTL`. An abort during a retry stops the retry and runs the same cleanup. |
| Measurement job, after `MEAS`, before the end of the test is known | The service sends `STOP` at once, also during the wait between two status reads. Then `QUIT`, `GTL`. |
| After the end of the test is known | No effect. The job ends normally with its result. The protocol records that the abort was ignored. |
| Job has ended | No effect. |

An aborted job ends in state `aborted`. An abort is not a failure. The service
reports each failed cleanup step, as after an error.

The first abort request of a job sets its cause: `aborted_by_client` for
`POST /api/v1/jobs/{id}/abort`, `service_stopping` for a
[service stop](#service-stop). A later request has no other effect: the
protocol only records it, and the cause stays the same.

## Service stop

A service stop (for example `SIGTERM` at a host shutdown) is an abort of every
running measurement job. Closing the serial port does not stop a test: the
service must send `STOP` before it closes the port. The stop has these steps:

1. The service refuses new jobs. `POST /api/v1/jobs` returns 503 with
   `{"error": "service_stopping"}`. This is the first check, before the body is
   parsed. The service sends nothing to the instrument and does not change the
   port owner.
2. The service requests an abort with the cause `service_stopping` for each
   running measurement job. The protocol records
   `abort requested: the service is stopping` (warning) before the service
   sends anything for it. The [abort](#abort) table applies unchanged: no
   further setting and no `MEAS` before `MEAS`; `STOP`, `QUIT`, `GTL` at once
   after `MEAS`; no effect after the end of the test is known. A readiness
   check runs to its end. Its protocol records that.
3. The service waits until all jobs have ended, but not longer than
   `limits.shutdown_timeout_s` (default 10 s) in total. This is one deadline
   for all jobs. Without running jobs, the service does not wait. The health
   endpoint, the job status, and the abort endpoint work as before during the
   wait.
4. For each job that still runs at the deadline, the service logs the error
   `shutdown timeout` with the port and the job id. The protocol of the job
   records `service stop timeout: the instrument state is unclear` (error).
   The job state stays `running`: the service does not know the end.
5. The service stops the HTTP server, closes the serial ports, stops the
   forwarding processes, and logs `service stop`.

The shutdown timeout only limits the wait. It does not make a job safe that
still runs at the timeout. Check the instrument with the manufacturer's
procedures. The next measurement job on that port finds a running test with
its first `*STB?` (see [service restart](#service-restart)).

A second stop request during the stop (a second `SIGTERM` or `SIGINT`) is
logged and ignored. It does not shorten the wait. The
[image integration guide](image-integration.md#stop-the-service) tells how
long the init system must wait.

## Service restart

The start script restarts the service after a crash (see
[image integration](image-integration.md#supervisor-loop)). After a restart:

- the service logs `service restart` with the restart count;
- for each port, it runs the stop command of the forwarding process, because a
  stale forwarding process can still run, and then starts the forwarding
  process again;
- all earlier job ids are unknown (404);
- the service sends nothing to an instrument on its own.

A test that was running at the crash can still run on the instrument. The
next measurement job on that port finds it with its first `*STB?`, sends
`STOP`, `QUIT`, `GTL`, and ends with `test_running_at_start`. The service never
starts a test again on its own. A readiness check reports the running test in
the `test_running` flag, but it does not stop it.
