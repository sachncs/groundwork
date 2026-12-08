# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: freshness limits and staleness rulings."""

import datetime

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import freshness

NOW = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)


def test_limit() -> None:
    """The limit is the first expected value, or one day."""
    claim = values.Claim(kind="freshness", column="at", expected=("60",))
    assert freshness.limit(claim) == datetime.timedelta(seconds=60)
    bare = values.Claim(kind="freshness", column="at")
    assert freshness.limit(bare) == datetime.timedelta(days=1)


def test_invalid() -> None:
    """A limit that is not positive whole seconds is refused."""
    for text in ("soon", "0", "-5"):
        claim = values.Claim(kind="freshness", column="at", expected=(text,))
        with pytest.raises(errors.Invalid):
            freshness.limit(claim)


def test_stale() -> None:
    """Old or unknown newest data breaks the claim."""
    claim = values.Claim(kind="freshness", column="at", expected=("3600",))
    recent = NOW - datetime.timedelta(minutes=5)
    old = NOW - datetime.timedelta(hours=2)
    assert not freshness.stale(claim, recent, NOW)
    assert freshness.stale(claim, old, NOW)
    assert freshness.stale(claim, None, NOW)
