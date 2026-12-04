# -*- coding: utf-8 -*-
"""Service log: write each event to standard error and, if set, to GELF."""
from __future__ import print_function

import sys

# Syslog levels, as GELF uses them.
ERROR, WARNING, INFO = 3, 4, 6
_NAMES = {ERROR: "ERROR", WARNING: "WARNING", INFO: "INFO"}


class Log(object):
    """Write service events to a stream and, if set, to a GELF sender."""

    def __init__(self, gelf=None, stream=None):
        """Use `gelf` (a GelfSender or None) and `stream` (default: standard error)."""
        self._gelf = gelf
        self._stream = stream or sys.stderr

    def _write(self, level, message, full_message, fields):
        """Write one event to the stream and to GELF."""
        extra = "".join(" %s=%s" % item for item in sorted(fields.items()))
        line = "%s %s%s\n" % (_NAMES[level], message, extra)
        if isinstance(line, unicode):
            line = line.encode("utf-8")
        self._stream.write(line)
        if full_message:
            self._stream.write(full_message.rstrip("\n") + "\n")
        self._stream.flush()
        if self._gelf is not None:
            self._gelf.send_fields(level, message, full_message, fields)

    def emit(self, level, message, fields):
        """Log an event of any level. `fields` (a dict) become extra fields."""
        self._write(level, message, None, fields)

    def info(self, message, full_message=None, **fields):
        """Log an event of level INFO. `fields` become extra fields."""
        self._write(INFO, message, full_message, fields)

    def warning(self, message, full_message=None, **fields):
        """Log an event of level WARNING. `fields` become extra fields."""
        self._write(WARNING, message, full_message, fields)

    def error(self, message, full_message=None, **fields):
        """Log an event of level ERROR. `fields` become extra fields."""
        self._write(ERROR, message, full_message, fields)
