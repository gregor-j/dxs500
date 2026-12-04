# DXS500 electrical testing

The DXS500 performs AC dielectric withstand tests and insulation-resistance
measurements on a specimen.

## Language

**AC Hipot test**:
A dielectric withstand test that applies a specified AC voltage to a specimen
and evaluates its current against the selected detection criteria.
_Avoid_: DC Hipot when referring to the standard DXS500 AC function

**Insulation-resistance measurement**:
A measurement of a specimen's insulation resistance under a specified DC test
voltage.
_Avoid_: Hipot when referring to resistance measurement

**Specimen**:
The item connected to the instrument for an electrical test or measurement.

**Parameter set**:
A numbered collection of stored settings for one measurement function.
_Avoid_: Default configuration when referring to a previously stored parameter set

**Test verdict**:
The pass or fail classification of a completed specimen test under its configured
criteria. A measurement value alone is not a test verdict.

**Job**:
One task that the client application sends to the job service for one port, for
example a readiness check or a measurement. The service runs the complete
instrument dialog for the job. A port has at most one job at a time.
_Avoid_: Request, command (a command is one serial instruction to the instrument)

**Readiness check**:
A job that identifies the instrument and reads its status. It configures
nothing and starts no test.
_Avoid_: Self-test, ping

**Forwarding process**:
An external process that the image configures for a port. It makes the serial
port available over the network to clients outside the job service. The job
service starts and stops it with the configured commands.
_Avoid_: Proxy, bridge

**Protocol line**:
One numbered entry in the protocol of a job: a step, a sent or received byte
sequence, an event, or a decision of the service. The job status returns the
protocol lines, and the service sends each of them as a GELF message.
_Avoid_: Log entry when referring to the job status

**Port takeover**:
The step in which the job service stops the forwarding process of a port and
opens the serial port exclusively, when the first job for that port arrives.
_Avoid_: Port sharing, port release

**Abort**:
The end of a running job on request of the operator, through the client
application, or on a service stop. The service stops a running test and ends
the job `aborted`. The cause code tells the first request: `aborted_by_client`
or `service_stopping`. An abort is not a failed specimen and not an
instrument fault.
_Avoid_: Cancel; `STOP` (the instrument command that an abort sends)

**Service stop**:
The controlled end of the job service, for example on `SIGTERM` at a host
shutdown. The service refuses new jobs (503 `service_stopping`), aborts each
running measurement job with the cause `service_stopping`, and lets a
readiness check run to its end. It waits for the jobs, at most the shutdown
timeout. Then it closes the serial ports and stops the forwarding processes.
A service stop is not a crash and not a restart.
_Avoid_: Shutdown (the host event), kill; port close (closing a port does not
stop a test)

**Shutdown timeout**:
The longest time that a service stop waits in total for the running jobs to
end (`limits.shutdown_timeout_s`, default 10 s). It is one deadline for all
jobs. A job that still runs at the shutdown timeout keeps its state, and the
service logs the error `shutdown timeout`: the instrument state is unclear.
The shutdown timeout only limits the wait; it does not make a job safe.
_Avoid_: Kill deadline (the limit of the init system, which must be longer)

**Cause code**:
A stable code that names why a job did not complete, for example
`instrument_not_identified`. A failed specimen is a test verdict, not a cause
code.
_Avoid_: Error message, error text

**Internal error**:
An unexpected exception of the service, for example a programming error. It
is not a communication failure and not an instrument fault. The job ends with
the cause code `internal_error`, after the cleanup of the reached phase if the
dialog is still synchronized.
_Avoid_: Crash (a crash ends the whole service), communication lost

**Step before MEAS**:
One exchange with the instrument before `MEAS` is sent, for example `REM`,
`*IDN?`, `*STB?`, `*ESR?`, a context command, or a setting. Only a step before
MEAS can be repeated. `MEAS` and every exchange after it are never repeated.
_Avoid_: Retryable command

**Attempt**:
One send of a step before MEAS and the wait for its acknowledgement or reply.
The first attempt and each repetition are attempts.
_Avoid_: Try, round

**Retry limit**:
The highest number of repetitions of one step before MEAS
(`limits.max_retries`). A step has at most the retry limit plus one attempts.
_Avoid_: Attempt limit, max attempts

**Resynchronization**:
The wait after a failed attempt until no byte arrives for the quiet period
(`limits.quiet_period_s`). All pending bytes are logged. After it, the dialog
is "synchronized again" and a repetition is allowed. If the line does not
become quiet in time, nothing more is sent.
_Avoid_: Flush, clearing the buffer

**Cleanup**:
The commands that bring the instrument back to a known state at the end of a
job: `STOP` after `MEAS`, `QUIT` inside a menu, then `GTL`. It runs after a
failure, after an abort, and at the normal end. A cleanup step is never
repeated. A cleanup is not an abort: an abort is the request of the operator,
the cleanup is what the service then sends.
_Avoid_: Reset, recovery
