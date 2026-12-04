# Image integration

This guide is for image maintainers. It tells how to install the job service
in the image of the instrument host. Building, distributing, and rolling out
the image are outside this repository.

## Safety

The job service is not a safety device. The emergency stop, the interlock
(safety loop), and the manufacturer's safety procedures of the instrument stay
authoritative. See [safety and recovery](../device/safety-and-recovery.md).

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

Today, the image starts one forwarding process per serial port at boot. The
service now does this. To change the image:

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

To stop the service, send `SIGTERM` (or `SIGINT`) to the start script. The
script passes `SIGTERM` to the service. The service stops the forwarding
processes that it started, closes the serial ports, logs `service stop`, and
exits with code 0. Then the script ends.

### Supervisor loop

The start script runs the service in a supervisor loop:

| Exit code of the service | Meaning | Action of the script |
| --- | --- | --- |
| 0 | Clean stop | The script ends with code 0. |
| 2 | Configuration error (or wrong arguments) | The script ends with code 2. A restart cannot help. |
| Other | Crash | The script writes the exit code and the restart count to standard error, waits `DXS500_RESTART_DELAY` seconds (default 2), and starts the service again. |

The script passes the restart count in `DXS500_RESTART_COUNT` to the service.
After a restart, the service:

1. logs `service start` and `service restart` with the restart count;
2. for each port, runs the stop command and then the start command of the
   forwarding process, because the crashed service can leave a forwarding
   process running;
3. sends nothing to an instrument on its own.

Before a crash exit, the service logs `service crash` with the traceback. The
[job lifecycle](job-lifecycle.md#service-restart) tells what happens to jobs
and to a running test.

While the service runs, it checks the forwarding processes every
`limits.supervise_interval_s` seconds. It logs `forwarding process died` and
starts a dead forwarding process again. A failed start is logged once and
tried again at each check.

### Port takeover

When the first job for a port arrives, the service runs the stop command of
that port's forwarding process and opens the serial port itself. It keeps the
port until the service stops and does not start that forwarding process again.
Other ports keep their forwarding processes. The health endpoint
(`GET /api/v1/health`) shows the owner of each port: `forwarding_process`,
`service`, or `unused`. After a takeover, a client that uses the forwarding
process of that port cannot reach the instrument until the service restarts.
Details are in the [job lifecycle](job-lifecycle.md#port-takeover).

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
| `job crash` | `_job_id`; `full_message` has the traceback |

A configuration error is sent to GELF only if the file has a usable `gelf`
object.
