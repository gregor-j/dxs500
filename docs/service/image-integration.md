# Image integration

This guide is for image maintainers. It tells how to install the job service
in the image of the instrument host. Building, distributing, and rolling out
the image are outside this repository.

## Safety

Read the [job service safety statement](README.md#safety) before you install
the service.

## Requirements

- Python 2.7.16 and pyserial 3.4. The service uses only the standard library
  in addition. Nothing must be installed on the host.
- The repository files `start-service.sh` and the directory `dxs500service/`
  in the same directory. The tests are not necessary on the host.
- One configuration file, see the [configuration reference](configuration.md).
- A user that is not root and that has the [serial permissions](#serial-permissions).

## Start script

    start-service.sh <absolute-path-to-config.json>

The script changes to its own directory before it starts the service.
Therefore give an absolute path to the configuration file. A relative path is
relative to the directory of the script.

### Replace the forwarding start-up

Without the job service, the image starts one forwarding process per serial
port at boot. With the job service, the service starts these forwarding
processes. To change the image:

1. For each port of the configuration, put the command that the image now
   uses to start the forwarding process into `forwarding.start`. Put the
   command that stops it into `forwarding.stop`. The stop command must also
   stop a forwarding process that an earlier, crashed service started.
2. Remove the start of these forwarding processes from the boot of the image.
   Otherwise two programs use the same port.
3. Start `start-service.sh` at boot instead, as the user of the service.
4. Leave the start-up of ports that are not in the configuration unchanged.

At start-up, the service starts the forwarding process of each configured
port, as the image did before. Each forwarding process then works as before
until the first job for its port arrives.

### Stop the service

To stop the service, send `SIGTERM` (or `SIGINT`) to the start script. The
script passes `SIGTERM` to the service. The service stops in this order:

1. It refuses new jobs: `POST /api/v1/jobs` returns 503 with
   `{"error": "service_stopping"}`.
2. It aborts each running measurement job with the cause `service_stopping`.
   Each job runs its abort cleanup (for example `STOP`, `QUIT`, `GTL` after
   `MEAS`). A readiness check runs to its end.
3. It waits until all jobs have ended, but not longer than
   `limits.shutdown_timeout_s` (default 10 s) in total. The HTTP API stays
   available during this wait.
4. For each job that still runs after this time, it logs the error
   `shutdown timeout`. The instrument state is then unclear: check the
   instrument with the manufacturer's procedures.
5. It stops the HTTP server.
6. It closes the serial ports and stops the forwarding processes that it
   started.
7. It logs `service stop` and exits with code 0, also after a shutdown
   timeout. Then the script ends.

A second `SIGTERM` or `SIGINT` during the stop is logged
(`stop request ignored: the service is stopping`) and has no other effect.
The [job lifecycle](job-lifecycle.md#service-stop) tells what happens to the
jobs.

Closing the serial port does not stop a test on the instrument. Therefore
`SIGKILL` must not interrupt the stop. Set the kill deadline of the init
system (for example the stop timeout of the service unit) to at least:

- `limits.shutdown_timeout_s`,
- plus 5 s for each stop stage of each forwarding process that the service
  stops (the stop command, SIGTERM, SIGKILL: up to 15 s for each port that
  still has its forwarding process),
- plus a margin.

### Supervisor loop

The start script runs the service in a supervisor loop:

| Exit code of the service | Meaning | Action of the script |
| --- | --- | --- |
| 0 | Clean stop | The script ends with code 0. |
| 2 | Configuration error (or wrong arguments) | The script ends with code 2. A restart cannot help. |
| Other | Crash | The script writes the exit code and the restart count to standard error, waits `DXS500_RESTART_DELAY` seconds (default 2), and starts the service again. |

The script passes the restart count in `DXS500_RESTART_COUNT` to the service.
Before a crash exit, the service logs `service crash` with the traceback.
After a restart, the service runs the stop command of each forwarding process
before it starts the process again. Make sure that `forwarding.stop` can stop
a forwarding process that the crashed service started. The
[job lifecycle](job-lifecycle.md#service-restart) tells what the service does
after a restart, and what happens to jobs and to a running test.

While the service runs, it checks the forwarding processes every
`limits.supervise_interval_s` seconds. It logs `forwarding process died` and
starts a dead forwarding process again. A failed start is logged once and
tried again at each check.

### Port takeover

The first job for a port stops the forwarding process of that port. The
[job lifecycle](job-lifecycle.md#port-takeover) tells the procedure. For the
image, this has these effects:

- The stop command of each configured port must really end its forwarding
  process (see [serial permissions](#serial-permissions)). The service also
  ends the forwarding process that it started itself: first with SIGTERM,
  then with SIGKILL, each with a wait of 5 seconds. A stop command that runs
  longer than 5 seconds is killed. A process that a crashed service left
  behind is not a child of the service: only the stop command can end it.
- A stop command that fails, hangs, or cannot start is logged as
  `forwarding process stop failed`. The takeover continues if the own
  forwarding process has ended.
- If the own forwarding process still runs after SIGKILL, the service does
  not open the serial port. The job ends with `port_unavailable`, and the
  service logs `port takeover failed`. The port owner stays
  `forwarding_process`, and the next job for the port tries the takeover
  again.
- After a takeover, a client that uses the forwarding process of that port
  cannot reach the instrument until the service restarts.
- The health endpoint (`GET /api/v1/health`) shows the owner of each port.

## Serial permissions

- The user of the service must be able to read and write each configured
  serial device, for example through the group that owns the device. Root is
  not necessary.
- The forwarding processes run as child processes of the service, with the
  same user. They need the same access.
- The user must be able to run the stop command of each forwarding process.
- The service opens the serial port exclusively (pyserial `exclusive=True`).
  This lock keeps out only programs that also lock the device. The stop
  command must therefore really end the forwarding process. No other program
  may use the device while the service owns it: a second reader can take
  bytes of the dialog.

## Logging (GELF)

The service sends each log message as one uncompressed GELF 1.1 JSON message
in one UDP datagram to `gelf.host` and `gelf.port`. It sends without a
buffer, and delivery is best effort. The service also writes each event to
standard error. The complete protocol of a job is always in the job status.

Fields of every message:

| Field | Value |
| --- | --- |
| `version` | `1.1` |
| `host` | Host name of the instrument host |
| `short_message` | English event text or protocol line |
| `full_message` | Only for some events, for example the traceback of a crash |
| `timestamp` | Seconds since the Unix epoch |
| `level` | Syslog level: 3 (error), 4 (warning), or 6 (info) |
| `_facility` | `gelf.facility` of the configuration |
| `_scope` | `measure_instruments` |
| `_service_version` | Version of the service |

Additional fields of each protocol line of a job:

| Field | Value |
| --- | --- |
| `_measure_instrument` | `DXS500` |
| `_job_id` | Job id |
| `_job_type` | `readiness`, `ac_hipot`, or `insulation_resistance` |
| `_port` | Port identifier |
| `_<name>` | Each field `<name>` of the job `context` |
| `_direction` | Only for a sent or received byte sequence: `tx` or `rx` |
| `_raw` | Only for a sent or received byte sequence: the bytes, with control characters escaped |

Service events outside a job:

| `short_message` | Additional fields |
| --- | --- |
| `service start` | `_http_port` |
| `service restart` | `_restart_count` |
| `service stop` | None |
| `service crash` | None; `full_message` has the traceback |
| `configuration error` | None; `full_message` has the cause |
| `forwarding process started`, `forwarding process stopped`, `forwarding process died` | `_port` |
| `forwarding process start failed`, `forwarding process stop failed` | `_port`, `_error` |
| `port takeover` | `_port` |
| `port takeover failed` | `_port`, `_error` |
| `job crash` | `_job_id`; `full_message` has the traceback |
| `shutdown timeout` (level 3) | `_port`, `_job_id`; the job still ran when the shutdown timeout ran out. The instrument state is unclear. |
| `stop request ignored: the service is stopping` (level 4) | None |

A configuration error is sent to GELF only if the file has a usable `gelf`
object.
