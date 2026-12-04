#!/bin/sh
# Start the job service in a supervisor loop.
# Usage: start-service.sh <config.json>
# Restart the service after a crash. The service logs each restart (GELF).
# Stop after a clean exit or a configuration error: a restart cannot help then.
# Environment: PYTHON (interpreter, default python), DXS500_RESTART_DELAY (seconds, default 2).
cd "$(dirname "$0")" || exit 1
[ $# -eq 1 ] || { echo "usage: $0 <config.json>" >&2; exit 2; }
restarts=0
child=
trap 'stopping=1; [ -n "$child" ] && kill -TERM "$child" 2>/dev/null' TERM INT
while :; do
    DXS500_RESTART_COUNT=$restarts ${PYTHON:-python} -m dxs500service "$1" &
    child=$!
    wait "$child"
    code=$?
    if [ -n "$stopping" ]; then wait "$child" 2>/dev/null; exit 0; fi
    case $code in
        0|2) exit "$code" ;;
    esac
    restarts=$((restarts + 1))
    echo "service exited with code $code; restart $restarts" >&2
    sleep "${DXS500_RESTART_DELAY:-2}"
done
