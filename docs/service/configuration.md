# Configuration reference

One JSON file defines all deployment values. The image supplies the file. The
repository contains only [`config.example.json`](../../config.example.json)
with placeholders. Replace every placeholder with the value of your
installation. Do not commit real values to this repository.

The service checks the complete file at start-up. A missing file, invalid
JSON, a missing required key, an unknown key, or a value out of range stops
the start-up. The service writes the cause to standard error, sends it to GELF
when the file has a usable `gelf` object, and exits with code 2. The
[start script](image-integration.md#supervisor-loop) does not restart the
service after exit code 2.

## Structure

    {
      "ports": {"<port-id>": {"device": ..., "line": {...}, "forwarding": {...}}},
      "http": {"host": ..., "port": ...},
      "gelf": {"host": ..., "port": ..., "facility": ...},
      "limits": {...}
    }

All four top-level keys are required. No other key is allowed.

## `ports`

An object with at least one port. The key is the port identifier. The client
application sends it in the field `port` of each job. The identifier has only
the characters `A-Z`, `a-z`, `0-9`, `.`, `_`, and `-`.

| Field | Type and range | Meaning | Placeholder example |
| --- | --- | --- | --- |
| `ports.<id>` | Object | One serial port and its forwarding process | `"port-1"` |
| `ports.<id>.device` | Non-empty string | Local serial device of the port | `"/dev/<serial-device>"` |
| `ports.<id>.line.baudrate` | Integer, 50-4000000 | Baud rate | `9600` |
| `ports.<id>.line.bytesize` | 5, 6, 7, or 8 | Data bits | `8` |
| `ports.<id>.line.parity` | `"N"`, `"E"`, `"O"`, `"M"`, or `"S"` | Parity | `"N"` |
| `ports.<id>.line.stopbits` | 1, 1.5, or 2 | Stop bits | `1` |
| `ports.<id>.forwarding.start` | Non-empty list of non-empty strings | Command that starts the forwarding process of the port. The service runs it without a shell. | `["/path/to/forwarder", "<arguments>"]` |
| `ports.<id>.forwarding.stop` | Non-empty list of non-empty strings | Command that stops the forwarding process of the port, also one that an earlier, crashed service started | `["/path/to/forwarder-stop", "<arguments>"]` |

All fields of `line` and `forwarding` are required. Set the line settings to
the settings of the instrument, see
[serial communication](../device/serial-communication.md). The service uses
no flow control: the XON byte is part of the dialog.

## `http`

| Field | Type and range | Meaning | Placeholder example |
| --- | --- | --- | --- |
| `http.host` | Non-empty string | Address on which the HTTP API listens | `"<listen-address>"` |
| `http.port` | Integer, 0-65535 | TCP port of the HTTP API. 0 lets the operating system select a free port (for tests only). | `8080` |

## `gelf`

| Field | Type and range | Meaning | Placeholder example |
| --- | --- | --- | --- |
| `gelf.host` | Non-empty string | Host name or address of the central log server | `"logs.example.invalid"` |
| `gelf.port` | Integer, 1-65535 | UDP port of the GELF input | `12201` |
| `gelf.facility` | Non-empty string | Value of the field `_facility` in each message. Use the facility of the client application, so that both send to the same stream. | `"example-facility"` |

## `limits`

| Field | Required | Type and range | Meaning | Placeholder example |
| --- | --- | --- | --- | --- |
| `limits.max_retries` | Yes | Integer, 0-100 | Retry limit: the highest number of repetitions of one step before `MEAS` | `3` |
| `limits.command_timeout_s` | Yes | Number, above 0 up to 3600 | Seconds to wait for the acknowledgement and the reply of one step | `2.0` |
| `limits.job_timeout_s` | Yes | Number, above 0 up to 86400 | Seconds that a test can run longer than its planned rise, hold, and fall times. After that, the job ends with `state_unclear`. | `600.0` |
| `limits.supervise_interval_s` | Yes | Number, above 0 up to 3600 | Seconds between two checks of the forwarding processes. A dead process or a failed start is started again at the next check. | `1.0` |
| `limits.status_poll_interval_s` | No (default 0.5) | Number, above 0 up to 60 | Seconds between two status reads while a test runs | `0.5` |
| `limits.quiet_period_s` | No (default 0.2) | Number, above 0 up to 10 | Seconds without a received byte after which the dialog is synchronized again. Provisional until V1 is verified. | `0.2` |
| `limits.shutdown_timeout_s` | No (default 10) | Number, above 0 up to 3600 | Seconds that a [service stop](job-lifecycle.md#service-stop) waits in total for the running jobs to end. The kill deadline of the init system must be longer, see [image integration](image-integration.md#stop-the-service). | `10.0` |

## Start script environment

The [start script](image-integration.md#start-script) reads these environment
variables. They are not part of the configuration file.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PYTHON` | `python` | Python 2.7 interpreter that runs the service |
| `DXS500_RESTART_DELAY` | `2` | Seconds to wait before a restart after a crash |

The start script sets `DXS500_RESTART_COUNT` for the service. Do not set it
yourself.
