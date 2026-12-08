# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Trust: the OKF tier and freshness of a concept.

A verification counts only while it is current: made no earlier than
the content was last generated. A concept with no current events is
unverified; with current events from machines alone it is
machine-confirmed; with any current event from a person it is
human-reviewed. Freshness is separate: a concept whose lease has run
out is stale, whatever its tier.

Typical use:

    >>> import datetime
    >>> from groundwork.bundle import trust
    >>> from groundwork.core import values
    >>> day = datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc)
    >>> concept = values.Concept(
    ...     path="glossary/pat",
    ...     kind="Reference",
    ...     verified=(values.Event(by="human:ana", at=day),),
    ... )
    >>> trust.tier(concept)
    <Tier.HUMAN: 'human-reviewed'>
    >>> trust.stale(concept, day)
    False
"""

import datetime

from groundwork.core import values


def current(concept: values.Concept) -> tuple[values.Event, ...]:
    """Lists the verification events that still vouch for a concept.

    Args:
        concept: The concept.

    Returns:
        The events made at or after the content was generated, or
        every event when no generation is recorded.
    """
    if concept.generated is None:
        return concept.verified
    since = concept.generated.at
    return tuple(event for event in concept.verified if event.at >= since)


def tier(concept: values.Concept) -> values.Tier:
    """Computes the trust tier of a concept from its current events.

    Args:
        concept: The concept.

    Returns:
        HUMAN when a person verified the current content, MACHINE when
        only machines did, and UNVERIFIED when nobody did.
    """
    events = current(concept)
    if any(event.human() for event in events):
        return values.Tier.HUMAN
    if events:
        return values.Tier.MACHINE
    return values.Tier.UNVERIFIED


def stale(concept: values.Concept, now: datetime.datetime) -> bool:
    """Reports whether a concept's lease has run out.

    Args:
        concept: The concept.
        now: The moment to judge at, timezone-aware.

    Returns:
        True when the concept has a lease and now is past it. A lease
        that could not be read is always past.
    """
    return concept.lease is not None and now > concept.lease
