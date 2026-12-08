# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: routing changes to the fact lane or the review lane."""

import dataclasses

from groundwork.bundle import trust
from groundwork.core import values
from groundwork.sources import fingerprints
from groundwork.watch import changes
from groundwork.watch import lanes
from groundwork.watch import schema
from tests.watch import fakes

ORDERS = fakes.table("acme.sales.orders", ("id", "INT64"))
TABLED = dataclasses.replace(
    fakes.bound("sales/orders", ORDERS),
    body=schema.update("# Orders\n", ORDERS.columns),
)


def change(
    kind: changes.Kind, asset: values.Asset | None = None
) -> changes.Change:
    """Builds a change of the orders table.

    Args:
        kind: The kind of change.
        asset: The asset as surveyed now, if it still exists.

    Returns:
        The change, carrying the asset's fingerprint when given.
    """
    return changes.Change(
        kind=kind,
        source=fakes.SOURCE,
        asset=ORDERS.name,
        concept="sales/orders",
        detail="",
        surveyed=asset,
        fingerprint=fingerprints.fingerprint(asset) if asset else None,
    )


def test_human() -> None:
    """Every change to a human-reviewed concept goes to review."""
    concept = fakes.bound("sales/orders", ORDERS, human=True)
    for kind in changes.Kind:
        assert lanes.route(change(kind, ORDERS), concept) == lanes.REVIEW
    text = lanes.apply(change(changes.Kind.REMOVED), concept, fakes.NOW)
    assert isinstance(text, str)
    assert text.startswith("removed: warehouse/acme.sales.orders")


def test_review() -> None:
    """Additions, renames, meaning and metrics always need review."""
    concept = fakes.bound("sales/orders", ORDERS)
    assert lanes.route(change(changes.Kind.ADDED), None) == lanes.REVIEW
    assert lanes.route(change(changes.Kind.RENAMED), concept) == "review"
    assert lanes.route(change(changes.Kind.MEANING), concept) == "review"
    metric = dataclasses.replace(concept, kind=lanes.METRIC)
    assert lanes.route(change(changes.Kind.REMOVED), metric) == "review"
    named = dataclasses.replace(concept, extensions={"attester": "x.sql"})
    assert lanes.route(change(changes.Kind.REMOVED), named) == "review"


def test_removed() -> None:
    """A removed asset deprecates its concept; generated stays."""
    removed = lanes.apply(change(changes.Kind.REMOVED), TABLED, fakes.NOW)
    assert isinstance(removed, values.Concept)
    assert removed.status is values.Status.DEPRECATED
    assert removed.generated == TABLED.generated


def test_broken() -> None:
    """A broken claim makes the concept stale now, nothing more."""
    broken = dataclasses.replace(
        change(changes.Kind.BROKEN, ORDERS),
        claims=(values.Claim(kind="unique", column="id"),),
    )
    assert lanes.route(broken, TABLED) == lanes.FACT
    stale = lanes.apply(broken, TABLED, fakes.NOW)
    assert isinstance(stale, values.Concept)
    assert stale.lease == fakes.NOW
    assert dataclasses.replace(stale, lease=None) == TABLED
    text = lanes.propose(broken, TABLED, ("sales/lines", "top"))
    assert "unique on id" in text
    assert text.endswith("Affects sales/lines, top.")


def test_added() -> None:
    """Added and retyped columns rewrite the schema table as a fact."""
    wider = fakes.table(
        ORDERS.name, ("id", "STRING"), ("at", "DATE"), description="New."
    )
    found = change(changes.Kind.STRUCTURE, wider)
    assert lanes.route(found, TABLED) == lanes.FACT
    updated = lanes.apply(found, TABLED, fakes.NOW)
    assert isinstance(updated, values.Concept)
    assert schema.columns(updated.body) == {"id": "STRING", "at": "DATE"}
    assert updated.generated == values.Event(by=lanes.PRODUCER, at=fakes.NOW)
    assert updated.binding is not None and TABLED.binding is not None
    recorded = TABLED.binding.fingerprint
    assert recorded is not None
    assert updated.binding.fingerprint == dataclasses.replace(
        fingerprints.fingerprint(wider), meaning=recorded.meaning
    )
    assert trust.tier(updated) is values.Tier.UNVERIFIED


def test_dropped() -> None:
    """A dropped column, or a retyped joined one, needs review."""
    narrow = fakes.table(ORDERS.name, ("at", "DATE"))
    assert lanes.route(change(changes.Kind.STRUCTURE, narrow), TABLED) == (
        lanes.REVIEW
    )
    retyped = fakes.table(ORDERS.name, ("id", "STRING"))
    joined = dataclasses.replace(
        TABLED, extensions={"x-groundwork-joins": [{"target": "sales/x"}]}
    )
    assert lanes.route(change(changes.Kind.STRUCTURE, retyped), joined) == (
        lanes.REVIEW
    )
    wider = fakes.table(ORDERS.name, ("id", "INT64"), ("at", "DATE"))
    assert lanes.route(change(changes.Kind.STRUCTURE, wider), joined) == (
        lanes.FACT
    )
    assert lanes.route(change(changes.Kind.STRUCTURE), TABLED) == "review"


def test_recreated() -> None:
    """A recreation is a fact only when structure and meaning held."""
    again = dataclasses.replace(ORDERS, created=fakes.NOW)
    same = change(changes.Kind.RECREATED, again)
    assert lanes.route(same, TABLED) == lanes.FACT
    updated = lanes.apply(same, TABLED, fakes.NOW)
    assert isinstance(updated, values.Concept)
    assert updated.body == TABLED.body
    assert updated.generated == TABLED.generated
    assert updated.binding is not None
    assert updated.binding.fingerprint == fingerprints.fingerprint(again)
    other = dataclasses.replace(again, description="Changed.")
    assert lanes.route(change(changes.Kind.RECREATED, other), TABLED) == (
        lanes.REVIEW
    )
    unbound = dataclasses.replace(TABLED, binding=None)
    assert lanes.route(same, unbound) == lanes.REVIEW


def test_unrecorded() -> None:
    """A fact on a binding with no fingerprint records the new one."""
    assert TABLED.binding is not None
    blank = dataclasses.replace(
        TABLED, binding=dataclasses.replace(TABLED.binding, fingerprint=None)
    )
    wider = fakes.table(ORDERS.name, ("id", "INT64"), ("at", "DATE"))
    updated = lanes.apply(
        change(changes.Kind.STRUCTURE, wider), blank, fakes.NOW
    )
    assert isinstance(updated, values.Concept)
    assert updated.binding is not None
    assert updated.binding.fingerprint == fingerprints.fingerprint(wider)
    unbound = dataclasses.replace(TABLED, binding=None)
    loose = lanes.apply(
        change(changes.Kind.STRUCTURE, wider), unbound, fakes.NOW
    )
    assert isinstance(loose, values.Concept)
    assert loose.binding is None


def test_propose() -> None:
    """Proposals name renames, additions and unknown concepts."""
    rename = dataclasses.replace(
        change(changes.Kind.RENAMED), target="acme.sales.purchases"
    )
    text = lanes.apply(rename, TABLED, fakes.NOW)
    assert isinstance(text, str)
    assert "Proposed rename to acme.sales.purchases; not applied." in text
    added = lanes.apply(change(changes.Kind.ADDED, ORDERS), None, fakes.NOW)
    assert isinstance(added, str)
    assert "(no concept): changed. Draft a concept for it." in added
