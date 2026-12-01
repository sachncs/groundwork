# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: classifying every kind of change."""

import dataclasses
from collections.abc import Sequence

from groundwork.core import values
from groundwork.sources import fingerprints
from groundwork.watch import changes
from groundwork.watch import classify
from tests.watch import fakes

ORDERS = fakes.table("acme.sales.orders", ("id", "INT64"))


def compare(
    concepts: Sequence[values.Concept],
    assets: Sequence[values.Asset],
    profiles: dict[str, values.Profile] | None = None,
) -> tuple[changes.Change, ...]:
    """Classifies with every asset fingerprinted as a source would.

    Args:
        concepts: The bound concepts.
        assets: The surveyed assets.
        profiles: The profiles, by asset name.

    Returns:
        The changes.
    """
    marks = {asset.name: fingerprints.fingerprint(asset) for asset in assets}
    return classify.compare(concepts, assets, marks, profiles or {})


def kinds(found: Sequence[changes.Change]) -> list[str]:
    """Lists the kinds of changes.

    Args:
        found: The changes.

    Returns:
        Each change's kind value, in order.
    """
    return [change.kind.value for change in found]


def test_unchanged() -> None:
    """An asset that matches its recorded fingerprint is no change."""
    assert not compare([fakes.bound("sales/orders", ORDERS)], [ORDERS])


def test_added() -> None:
    """An asset no concept is bound to is added, with its survey."""
    [change] = compare([], [ORDERS])
    assert change.kind is changes.Kind.ADDED
    assert change.concept is None
    assert change.surveyed == ORDERS
    assert change.fingerprint == fingerprints.fingerprint(ORDERS)


def test_removed() -> None:
    """A bound asset the survey no longer holds is removed."""
    [change] = compare([fakes.bound("sales/orders", ORDERS)], [])
    assert change.kind is changes.Kind.REMOVED
    assert change.concept == "sales/orders"
    assert change.source == fakes.SOURCE
    assert change.surveyed is None


def test_deprecated() -> None:
    """A concept already deprecated is never reported removed again."""
    concept = dataclasses.replace(
        fakes.bound("sales/orders", ORDERS), status=values.Status.DEPRECATED
    )
    assert not compare([concept], [])


def test_recreated() -> None:
    """Drop and recreate keeps the name but changes the identity."""
    concept = fakes.bound("sales/orders", ORDERS)
    again = dataclasses.replace(ORDERS, created=fakes.NOW)
    found = compare([concept], [again])
    assert kinds(found) == ["recreated"]


def test_structure() -> None:
    """A new column changes structure but not meaning."""
    concept = fakes.bound("sales/orders", ORDERS)
    wider = fakes.table("acme.sales.orders", ("id", "INT64"), ("at", "DATE"))
    assert kinds(compare([concept], [wider])) == ["structure"]
    retyped = fakes.table("acme.sales.orders", ("id", "STRING"))
    assert kinds(compare([concept], [retyped])) == ["structure"]


def test_meaning() -> None:
    """A new source description changes meaning only."""
    concept = fakes.bound("sales/orders", ORDERS)
    described = dataclasses.replace(ORDERS, description="All orders.")
    [change] = compare([concept], [described])
    assert change.kind is changes.Kind.MEANING


def test_renamed() -> None:
    """A drop and an add of one structure are a proposed rename."""
    concept = fakes.bound("sales/orders", ORDERS)
    moved = dataclasses.replace(ORDERS, name="acme.sales.purchases")
    other = fakes.table("acme.sales.refunds", ("code", "STRING"))
    found = compare([concept], [moved, other])
    assert kinds(found) == ["renamed", "added"]
    renamed = found[0]
    assert renamed.asset == "acme.sales.orders"
    assert renamed.target == "acme.sales.purchases"
    assert renamed.concept == "sales/orders"
    assert found[1].asset == "acme.sales.refunds"


def test_unpaired() -> None:
    """A drop pairs only with a fingerprinted add of its structure."""
    concept = fakes.bound("sales/orders", ORDERS)
    assert concept.binding is not None
    blank = dataclasses.replace(
        concept,
        binding=dataclasses.replace(concept.binding, fingerprint=None),
    )
    moved = dataclasses.replace(ORDERS, name="acme.sales.purchases")
    assert kinds(compare([blank], [moved])) == ["removed", "added"]
    found = classify.compare([concept], [moved], {}, {})
    assert kinds(found) == ["removed", "added"]
    assert found[1].fingerprint is None


def test_unrecorded() -> None:
    """A concept with no recorded fingerprint is not compared."""
    concept = fakes.bound("sales/orders", ORDERS)
    assert concept.binding is not None
    blank = dataclasses.replace(
        concept,
        binding=dataclasses.replace(concept.binding, fingerprint=None),
    )
    described = dataclasses.replace(ORDERS, description="All orders.")
    assert not compare([blank], [described])


def test_broken() -> None:
    """A profile with broken claims reports them."""
    concept = fakes.bound("sales/orders", ORDERS)
    claim = values.Claim(kind="unique", column="id")
    profile = values.Profile(rows=3, modified=None, broken=(claim,))
    [change] = compare([concept], [ORDERS], {ORDERS.name: profile})
    assert change.kind is changes.Kind.BROKEN
    assert change.claims == (claim,)
    assert "id" in change.detail
    healthy = values.Profile(rows=3, modified=None)
    assert not compare([concept], [ORDERS], {ORDERS.name: healthy})


def test_unbound() -> None:
    """Concepts without a binding are ignored."""
    term = values.Concept(path="glossary/pat", kind="Reference")
    assert kinds(compare([term], [ORDERS])) == ["added"]
