# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: each caller's daily budget of BigQuery bytes."""

import datetime
import types
from typing import Any

import pytest
from google.cloud import firestore

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import budget
from tests.conformance import meters as contract
from tests.server import fakes

ADA = values.Principal(name="ada@example.com")
BOB = values.Principal(name="bob@example.com")
NOON = datetime.datetime(2026, 12, 1, 12, tzinfo=datetime.timezone.utc)
LIMITS = values.Limits(bytes=40, budget=100)


def test_memory() -> None:
    """The in-memory meter honours the Meter contract."""
    contract.verify(budget.Memory())


def test_collection() -> None:
    """The Firestore meter honours the Meter contract."""
    store = fakes.Firestore()
    contract.verify(budget.Collection(store, fakes.Increment))


def test_documents() -> None:
    """A count's document hides the name and expires after days."""
    store = fakes.Firestore()
    meter = budget.Collection(store, fakes.Increment)
    meter.spend(ADA.name, NOON.date(), 9)
    assert len(store.documents) == 1
    name, fields = next(iter(store.documents.items()))
    assert name == budget.key(ADA.name, NOON.date())
    assert name.startswith("2026-12-01-") and ADA.name not in name
    assert budget.key("a/b", NOON.date()).count("/") == 0
    assert fields["bytes"] == 9
    assert fields["expiry"] == datetime.datetime(
        2026, 12, 4, tzinfo=datetime.timezone.utc
    )


def test_unavailable() -> None:
    """A Firestore failure is a breach, read or written."""
    store = fakes.Firestore()
    meter = budget.Collection(store, fakes.Increment)
    store.failure = "down"
    with pytest.raises(errors.Breach, match="could not be read"):
        meter.spent(ADA.name, NOON.date())
    with pytest.raises(errors.Breach, match="could not be counted"):
        meter.spend(ADA.name, NOON.date(), 1)
    purse = budget.Budget(LIMITS, meter)
    with pytest.raises(errors.Breach):
        purse.allow(ADA, NOON)


def test_firestore(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real meter is built over the named Firestore collection.

    Args:
        monkeypatch: Replaces the Firestore client.
    """
    made: list[str | None] = []

    def client(project: str | None = None) -> Any:
        """Builds a stand-in Firestore client.

        Args:
            project: The project.

        Returns:
            A client whose collection names itself.
        """
        made.append(project)
        return types.SimpleNamespace(collection=lambda name: name)

    monkeypatch.setattr(firestore, "Client", client)
    meter = budget.collection("spending", "acme")
    assert meter.reference == "spending"
    assert meter.increment is firestore.Increment
    assert made == ["acme"]


def test_allow() -> None:
    """The byte cap narrows to what is left, then the budget refuses."""
    purse = budget.Budget(LIMITS)
    assert purse.allow(ADA, NOON) is LIMITS
    purse.charge(ADA, NOON, 70)
    assert purse.allow(ADA, NOON) == values.Limits(bytes=30, budget=100)
    purse.charge(ADA, NOON, 30)
    with pytest.raises(errors.Breach, match="daily byte budget.*reached"):
        purse.allow(ADA, NOON)
    assert purse.allow(BOB, NOON) is LIMITS


def test_rollover() -> None:
    """A new UTC day starts from nothing."""
    purse = budget.Budget(LIMITS)
    late = datetime.datetime(2026, 12, 1, 23, 59, tzinfo=datetime.timezone.utc)
    purse.charge(ADA, late, 100)
    with pytest.raises(errors.Breach):
        purse.allow(ADA, late)
    east = datetime.timezone(datetime.timedelta(hours=5))
    same = datetime.datetime(2026, 12, 2, 4, 59, tzinfo=east)
    with pytest.raises(errors.Breach):
        purse.allow(ADA, same)
    after = datetime.datetime(2026, 12, 2, 0, 1, tzinfo=datetime.timezone.utc)
    assert purse.allow(ADA, after) is LIMITS
    naive = datetime.datetime(2026, 12, 1, 23, 59)
    assert budget.utc(naive) == late.date()


def test_unlimited() -> None:
    """A budget of 0 counts nothing and refuses nothing."""
    meter = budget.Memory()
    limits = values.Limits(bytes=40, budget=0)
    purse = budget.Budget(limits, meter)
    purse.charge(ADA, NOON, 10**15)
    assert purse.allow(ADA, NOON) is limits
    assert not meter.counts


def test_free() -> None:
    """A statement that billed nothing is not counted."""
    meter = budget.Memory()
    purse = budget.Budget(LIMITS, meter)
    purse.charge(ADA, NOON, 0)
    assert not meter.counts
    assert isinstance(budget.Budget(LIMITS).meter, budget.Memory)
