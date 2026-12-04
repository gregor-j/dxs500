FROM python:2.7.18-slim
ARG HTTP_PROXY
ARG HTTPS_PROXY
RUN --mount=type=secret,id=ca \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    pip install pyserial==3.4
WORKDIR /src
