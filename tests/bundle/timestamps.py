# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: reading and writing OKF timestamps."""

import datetime

from groundwork.bundle import timestamps

UTC = datetime.timezone.utc


def test_date() -> None:
    """A date alone means the start of that day in UTC."""
    midnight = datetime.datetime(2026, 12, 5, tzinfo=UTC)
    assert timestamps.parse("2026-12-05") == midnight
    assert timestamps.parse(datetime.date(2026, 12, 5)) == midnight


def test_offset() -> None:
    """Timestamps with an offset keep it; Z means UTC."""
    india = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    expected = datetime.datetime(2026, 12, 5, 10, 0, tzinfo=india)
    assert timestamps.parse("2026-12-05T10:00:00+05:30") == expected
    utc = datetime.datetime(2026, 12, 5, 10, 0, 0, 500000, tzinfo=UTC)
    assert timestamps.parse("2026-12-05t10:00:00.5z") == utc
    assert timestamps.parse(utc) == utc


def test_refuses() -> None:
    """Moments without an offset, or impossible dates, are refused."""
    naive = datetime.datetime(2026, 12, 5, 10, 0)
    for value in (
        "2026-12-05T10:00:00",
        naive,
        "2026-13-01",
        "2026-02-30T00:00:00Z",
        "next week",
        20261205,
        None,
    ):
        assert timestamps.parse(value) is None, value


def test_render() -> None:
    """Midnight UTC is written as a date, other moments in UTC."""
    india = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    midnight = datetime.datetime(2026, 12, 5, tzinfo=UTC)
    assert timestamps.render(midnight) == "2026-12-05"
    later = datetime.datetime(2026, 12, 5, 15, 30, tzinfo=india)
    assert timestamps.render(later) == "2026-12-05T10:00:00Z"
