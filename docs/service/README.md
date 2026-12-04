# Job service

The job service runs on the instrument host. It starts the forwarding process
of each configured port, supervises them, and reports the port state over HTTP.
This version runs the readiness check of the DXS500. The measurement jobs
(`ac_hipot`, `insulation_resistance`) and the abort endpoint follow later.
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
| `limits` | `max_retries`, `command_timeout_s`, `job_timeout_s`, `supervise_interval_s` |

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
(a configured port identifier), `type` (`readiness`), and `context` (an object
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
(`running`, `completed`, `failed`), `cause`, `result`, `parameters`,
`instrument` (the identity), and `lines`: the protocol lines with a sequence
number greater than `after` (default 0). Each line has `seq`, `timestamp`
(UTC), `level`, and an English `message`. An unknown id returns 404. The last
job of a port stays available until the next job starts on that port.

The result of a readiness check has the `identity` (`manufacturer`, `model`,
`serial_number`, `firmware`) and the decoded `status` byte (`raw` and one flag
per STB bit).

Cause codes of this version: `instrument_not_identified` (the reply of `*IDN?`
is not a DXS500; the service sends nothing more), `communication_lost`
(timeout, incomplete or malformed reply, or stray traffic; the service sends
nothing blindly afterwards), and `port_unavailable` (the serial port does not
open).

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
