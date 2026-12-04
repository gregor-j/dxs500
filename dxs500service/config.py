# -*- coding: utf-8 -*-
"""Read and check the deployment configuration (one JSON file)."""
from __future__ import print_function

import json
import re

_PORT_ID = re.compile(r"^[A-Za-z0-9._-]+$")
_PARITIES = ("N", "E", "O", "M", "S")


class ConfigError(Exception):
    """The configuration file is missing or not valid."""


def load_config(path):
    """Return the checked configuration from the JSON file at `path`."""
    try:
        with open(path) as config_file:
            raw = config_file.read()
    except IOError as error:
        raise ConfigError("cannot read configuration file %s: %s" % (path, error))
    try:
        config = json.loads(raw)
    except ValueError as error:
        raise ConfigError("configuration file %s is not valid JSON: %s" % (path, error))
    return check_config(config)


def check_config(config):
    """Raise ConfigError if `config` is not valid. Return `config` otherwise."""
    obj = _object(config, "configuration")
    _only_keys(obj, ("ports", "http", "gelf", "limits"), "configuration")
    ports = _object(_required(obj, "ports", "configuration"), "ports")
    if not ports:
        raise ConfigError("ports: at least one port is required")
    for port_id, port in ports.items():
        if not _PORT_ID.match(port_id):
            raise ConfigError("ports: invalid port identifier %r" % port_id)
        _check_port(port, "ports.%s" % port_id)
    http = _object(_required(obj, "http", "configuration"), "http")
    _only_keys(http, ("host", "port"), "http")
    _string(_required(http, "host", "http"), "http.host")
    _integer(_required(http, "port", "http"), "http.port", 0, 65535)
    gelf = _object(_required(obj, "gelf", "configuration"), "gelf")
    _only_keys(gelf, ("host", "port", "facility"), "gelf")
    _string(_required(gelf, "host", "gelf"), "gelf.host")
    _integer(_required(gelf, "port", "gelf"), "gelf.port", 1, 65535)
    _string(_required(gelf, "facility", "gelf"), "gelf.facility")
    _check_limits(_object(_required(obj, "limits", "configuration"), "limits"))
    return config


def _check_port(port, where):
    """Raise ConfigError if `port` (at `where`) is not a valid port setting."""
    port = _object(port, where)
    _only_keys(port, ("device", "line", "forwarding"), where)
    _string(_required(port, "device", where), where + ".device")
    line = _object(_required(port, "line", where), where + ".line")
    _only_keys(line, ("baudrate", "bytesize", "parity", "stopbits"), where + ".line")
    _integer(_required(line, "baudrate", where + ".line"), where + ".line.baudrate", 50, 4000000)
    if _required(line, "bytesize", where + ".line") not in (5, 6, 7, 8):
        raise ConfigError("%s.line.bytesize: must be 5, 6, 7 or 8" % where)
    if _required(line, "parity", where + ".line") not in _PARITIES:
        raise ConfigError("%s.line.parity: must be one of %s" % (where, ", ".join(_PARITIES)))
    if _required(line, "stopbits", where + ".line") not in (1, 1.5, 2):
        raise ConfigError("%s.line.stopbits: must be 1, 1.5 or 2" % where)
    forwarding = _object(_required(port, "forwarding", where), where + ".forwarding")
    _only_keys(forwarding, ("start", "stop"), where + ".forwarding")
    _command(_required(forwarding, "start", where + ".forwarding"), where + ".forwarding.start")
    _command(_required(forwarding, "stop", where + ".forwarding"), where + ".forwarding.stop")


def _check_limits(limits):
    """Raise ConfigError if `limits` is not a valid limits object."""
    spec = (
        ("max_retries", int, 0, 100),
        ("command_timeout_s", float, 0.0, 3600.0),
        ("job_timeout_s", float, 0.0, 86400.0),
        ("supervise_interval_s", float, 0.0, 3600.0),
    )
    _only_keys(limits, [name for name, _, _, _ in spec]
               + ["status_poll_interval_s", "quiet_period_s", "shutdown_timeout_s"], "limits")
    # Optional; the job manager uses 0.5 s when it is missing.
    if "status_poll_interval_s" in limits:
        _number(limits["status_poll_interval_s"], "limits.status_poll_interval_s", 0.0, 60.0,
                exclusive_low=True)
    # Optional; 0.2 s when it is missing. Provisional until V1 is verified.
    if "quiet_period_s" in limits:
        _number(limits["quiet_period_s"], "limits.quiet_period_s", 0.0, 10.0, exclusive_low=True)
    # Optional; the service stop waits 10 s when it is missing.
    if "shutdown_timeout_s" in limits:
        _number(limits["shutdown_timeout_s"], "limits.shutdown_timeout_s", 0.0, 3600.0,
                exclusive_low=True)
    for name, kind, low, high in spec:
        value = _required(limits, name, "limits")
        where = "limits." + name
        if kind is int:
            _integer(value, where, low, high)
        else:
            _number(value, where, low, high, exclusive_low=True)


def _object(value, where):
    if not isinstance(value, dict):
        raise ConfigError("%s: must be an object" % where)
    return value


def _required(obj, key, where):
    if key not in obj:
        raise ConfigError("%s: missing required key %r" % (where, key))
    return obj[key]


def _only_keys(obj, allowed, where):
    for key in obj:
        if key not in allowed:
            raise ConfigError("%s: unknown key %r" % (where, key))


def _string(value, where):
    """Raise ConfigError if `value` is not a non-empty string."""
    if not isinstance(value, basestring) or not value.strip():
        raise ConfigError("%s: must be a non-empty string" % where)


def _integer(value, where, low, high):
    """Raise ConfigError if `value` is not an integer from `low` to `high`."""
    if isinstance(value, bool) or not isinstance(value, (int, long)):
        raise ConfigError("%s: must be an integer" % where)
    if not low <= value <= high:
        raise ConfigError("%s: must be between %s and %s" % (where, low, high))


def _number(value, where, low, high, exclusive_low=False):
    """Raise ConfigError if `value` is not a number from `low` to `high`."""
    if isinstance(value, bool) or not isinstance(value, (int, long, float)):
        raise ConfigError("%s: must be a number" % where)
    if value > high or value < low or (exclusive_low and value == low):
        raise ConfigError("%s: must be between %s and %s" % (where, low, high))


def _command(value, where):
    """Raise ConfigError if `value` is not a non-empty list of non-empty strings."""
    if not isinstance(value, list) or not value:
        raise ConfigError("%s: must be a non-empty list of strings" % where)
    for item in value:
        if not isinstance(item, basestring) or not item:
            raise ConfigError("%s: must be a non-empty list of strings" % where)
