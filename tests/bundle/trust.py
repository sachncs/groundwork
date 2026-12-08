# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: trust tiers and freshness."""

import datetime

from groundwork.bundle import okf
from groundwork.bundle import trust
from groundwork.core import values

UTC = datetime.timezone.utc
EARLY = datetime.datetime(2026, 11, 1, tzinfo=UTC)
MIDDLE = datetime.datetime(2026, 11, 15, tzinfo=UTC)
LATE = datetime.datetime(2026, 12, 1, tzinfo=UTC)
MACHINE = "groundwork/0.1"


def concept(
    generated: values.Event | None, *events: values.Event
) -> values.Concept:
    """Builds a concept with the given generation and verifications.

    Args:
        generated: The generation event, if any.
        *events: The verification events.

    Returns:
        The concept.
    """
    return values.Concept(
        path="glossary/pat",
        kind="Reference",
        generated=generated,
        verified=events,
    )


def test_unverified() -> None:
    """No events, or only events older than the content, vouch none."""
    assert trust.tier(concept(None)) is values.Tier.UNVERIFIED
    regenerated = values.Event(by=MACHINE, at=LATE)
    old = values.Event(by="human:ana", at=MIDDLE)
    assert trust.tier(concept(regenerated, old)) is values.Tier.UNVERIFIED
    assert not trust.current(concept(regenerated, old))


def test_machine() -> None:
    """Current events from machines alone confirm, not review."""
    generated = values.Event(by=MACHINE, at=EARLY)
    check = values.Event(by="process:profiler", at=MIDDLE)
    stale = values.Event(
        by="human:ana", at=datetime.datetime(2026, 1, 1, tzinfo=UTC)
    )
    tier = trust.tier(concept(generated, stale, check))
    assert tier is values.Tier.MACHINE


def test_human() -> None:
    """Any current human event makes the concept human-reviewed."""
    generated = values.Event(by=MACHINE, at=MIDDLE)
    same = values.Event(by="human:ana", at=MIDDLE)
    assert trust.tier(concept(generated, same)) is values.Tier.HUMAN
    review = values.Event(by="human:ana", at=EARLY)
    assert trust.tier(concept(None, review)) is values.Tier.HUMAN


def test_stale() -> None:
    """A concept is stale once now passes its lease."""
    leased = values.Concept(path="a", kind="Reference", lease=MIDDLE)
    assert not trust.stale(leased, EARLY)
    assert not trust.stale(leased, MIDDLE)
    assert trust.stale(leased, LATE)
    assert not trust.stale(values.Concept(path="a", kind="Reference"), LATE)


def test_unreadable() -> None:
    """Unreadable leases are stale; unreadable events never vouch."""
    text = (
        "---\ntype: Reference\nstale_after: soon\n"
        "generated: {by: groundwork/0.1, at: whenever}\n"
        "verified: {by: human:ana, at: 2026-12-01}\n---\n"
    )
    parsed = okf.decode("glossary/pat", text)
    assert parsed is not None
    assert trust.stale(parsed, EARLY)
    assert trust.tier(parsed) is values.Tier.UNVERIFIED
