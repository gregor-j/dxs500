# Job service

The job service runs on the instrument host. It starts the forwarding process
of each configured port, supervises them, and reports the port state over HTTP.
This version is a skeleton. It has no job endpoints and no instrument driver.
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

Other paths return `404` with `{"error": "not_found"}`.

## Logging

The service sends GELF 1.1 messages over UDP for `service start`,
`service stop`, `service crash`, and `service restart`. Each message has the
configured facility, `_scope=measure_instruments`, `_service_version`, and the
host name. The service also writes each event to standard error.

## Test

The tests start the service in the same process. They use only HTTP, a local
UDP receiver for GELF, and a fake forwarding-process controller. Docker is the
only host requirement:

    tests/run.sh

Set `CA_CERT_FILE`, `HTTP_PROXY`, and `HTTPS_PROXY` when the host needs them.
