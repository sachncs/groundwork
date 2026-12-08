# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Timestamps: reading and writing the moments OKF records.

OKF writes a moment as an RFC 3339 timestamp with an offset, or as a
date alone, which means the start of that day in UTC. YAML may hand
either over as text or as a parsed date, so parse accepts all three
shapes and refuses anything without a known offset.

Typical use:

    >>> from groundwork.bundle import timestamps
    >>> timestamps.parse("2026-12-05")
    datetime.datetime(2026, 12, 5, 0, 0, tzinfo=datetime.timezone.utc)
    >>> timestamps.parse("yesterday") is None
    True
    >>> timestamps.render(timestamps.parse("2026-12-05T10:30:00Z"))
    '2026-12-05T10:30:00Z'
"""

import datetime
import re

DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MOMENT = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$"
)
PAST = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
FUTURE = datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)


def parse(value: object) -> datetime.datetime | None:
    """Reads an OKF timestamp from text or a YAML-parsed date.

    Args:
        value: A string, a datetime.date or a datetime.datetime.

    Returns:
        The moment, timezone-aware, or None when the value has no
        offset, is not a timestamp, or names an impossible date.
    """
    if isinstance(value, datetime.datetime):
        return value if value.tzinfo is not None else None
    if isinstance(value, datetime.date):
        return midnight(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        if DAY.match(text):
            return midnight(datetime.date.fromisoformat(text))
        if MOMENT.match(text):
            return datetime.datetime.fromisoformat(text.upper())
    except ValueError:
        return None
    return None


def midnight(day: datetime.date) -> datetime.datetime:
    """Turns a date into the start of that day in UTC.

    Args:
        day: The calendar date.

    Returns:
        Midnight UTC on that date.
    """
    return datetime.datetime(
        day.year, day.month, day.day, tzinfo=datetime.timezone.utc
    )


def render(moment: datetime.datetime) -> str:
    """Writes a moment the way OKF expects to read it.

    A moment at midnight UTC is written as a date alone, so dates read
    from a bundle are written back unchanged.

    Args:
        moment: A timezone-aware moment.

    Returns:
        A date, or an RFC 3339 timestamp in UTC ending in "Z".
    """
    utc = moment.astimezone(datetime.timezone.utc)
    if utc == midnight(utc.date()):
        return utc.date().isoformat()
    return utc.isoformat().replace("+00:00", "Z")
