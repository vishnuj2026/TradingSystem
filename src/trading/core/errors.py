"""Exception base classes shared across modules (decision 29)."""

from __future__ import annotations


class SafeMessageError(Exception):
    """An exception whose message is safe to log.

    By inheriting this, a class promises that its message is our own fixed text, plus at most
    names (of fields, secrets, types or files), enum members and configured limits. It never
    contains a data value, a secret, a response from outside, or the text of another exception.
    The logger writes the message through its redaction. Every other exception is logged by
    type and stack frames only.
    """
