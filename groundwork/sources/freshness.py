# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Freshness: whether an asset's newest data is recent enough.

A freshness claim asserts that an asset receives new data within an
age limit. The limit is the claim's first expected value, in seconds,
or one day when the claim gives none. Sources that know when their
newest data arrived use this scene to rule on the claim.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.sources import freshness
    >>> claim = values.Claim(kind="freshness", column="at",
    ...                      expected=("3600",))
    >>> freshness.limit(claim)
    datetime.timedelta(seconds=3600)
"""

import datetime

from groundwork.core import errors
from groundwork.core import values

DAY = 86400


def limit(claim: values.Claim) -> datetime.timedelta:
    """Reads the age limit a freshness claim asserts.

    Args:
        claim: A claim of kind "freshness".

    Returns:
        The maximum age of the newest data.

    Raises:
        errors.Invalid: The limit is not a positive whole number.
    """
    text = claim.expected[0] if claim.expected else str(DAY)
    if not text.isdigit() or int(text) <= 0:
        raise errors.Invalid(f"freshness limit {text!r} is not seconds")
    return datetime.timedelta(seconds=int(text))


def stale(
    claim: values.Claim,
    newest: datetime.datetime | None,
    now: datetime.datetime,
) -> bool:
    """Rules whether a freshness claim no longer holds.

    Args:
        claim: A claim of kind "freshness".
        newest: When the newest data arrived, or None if unknown.
        now: The current time, timezone-aware.

    Returns:
        True when no data is known or the newest is too old.
    """
    return newest is None or now - newest > limit(claim)
