#!/bin/sh
# Run the test suite in Python 2.7 with pyserial 3.4 (Docker is the only host requirement).
# Optional: CA_CERT_FILE (extra CA certificate for the build), HTTP_PROXY, HTTPS_PROXY.
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
secret=
if [ -n "$CA_CERT_FILE" ]; then secret="--secret id=ca,src=$CA_CERT_FILE"; fi
DOCKER_BUILDKIT=1 docker build -q $secret \
    --build-arg HTTP_PROXY --build-arg HTTPS_PROXY \
    -t dxs500-test -f "$root/tests/Dockerfile" "$root/tests" >/dev/null
docker run --rm -v "$root:/src" -w /src -e PYTHONDONTWRITEBYTECODE=1 \
    dxs500-test python -m unittest discover -s tests "$@"
