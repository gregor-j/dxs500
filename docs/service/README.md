# Job service

The measuring-instrument job service runs on the instrument host, next to the
instruments. The client application sends one job over HTTP. The service then
runs the complete instrument dialog, from `REM` to `GTL`, handles errors, and
returns the result, the test verdict, and the protocol.

This version supports the DXS500. It runs the readiness check, the AC Hipot
test (`ac_hipot`), and the insulation-resistance measurement
(`insulation_resistance`). The client application can abort a running job. The
service starts the forwarding process of each configured port, supervises it,
and does the port takeover when the first job for a port arrives. The service
sends nothing to an instrument on its own, also after a restart.

## Safety

The job service is not a safety device. The emergency stop, the interlock
(safety loop), and the manufacturer's safety procedures of the instrument stay
authoritative. A job result, a cause code, or a cleanup step is no proof that
the output is off or that the specimen is safe to touch. See
[safety and recovery](../device/safety-and-recovery.md).

## Documents

| Document | Reader | Content |
| --- | --- | --- |
| [HTTP API reference](api.md) | Client-application developer | Endpoints, request and response fields, status codes, job types, states, cause codes, results, parameters, status cursor |
| [Job lifecycle](job-lifecycle.md) | Client-application developer, support | One job per port, result retention, workflows, retry, cleanup, abort, no heartbeat, service restart |
| [Configuration reference](configuration.md) | Image maintainer | Every field of the configuration file, with placeholder examples |
| [Image integration](image-integration.md) | Image maintainer | Start script, replacement of the forwarding start-up, supervisor loop, port takeover, serial permissions, GELF fields |

## Runtime

Python 2.7.16, pyserial 3.4, and the standard library only. Code must not use
Python 3 syntax.

## Serial framing

The service handles the LF end of messages, the XON acknowledgement, the
CR end of query replies, and the asynchronous `Z` event as separate evidence.
The unverified framing details (V1) are in the `Framing` class of
`dxs500service/dxs500.py`. The XON byte is not used as flow control.

## Test

The tests start the service in the same process. They use only HTTP, a local
UDP receiver for GELF, a fake forwarding-process controller, and a scriptable
DXS500 simulator (`tests/simulator.py`) in place of the serial port. The
simulator scenarios are illustrative: they follow `docs/device/`. Docker is the
only host requirement:

    tests/run.sh

Set `CA_CERT_FILE`, `HTTP_PROXY`, and `HTTPS_PROXY` when the host needs them.
