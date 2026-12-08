# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the derived behaviour of core values."""

import dataclasses
import datetime
import decimal

import pytest

from groundwork.core import values

NOW = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)


def test_human() -> None:
    """Only the human scheme marks an event as a person's review."""
    assert values.Event(by="human:alice", at=NOW).human()
    assert not values.Event(by="team:finance", at=NOW).human()
    assert not values.Event(by="groundwork/gemini", at=NOW).human()


def test_numbers() -> None:
    """Receipts expose numbers, skipping booleans and text."""
    receipt = values.Receipt(
        source="ledger",
        statement="SELECT 1",
        rows=((1, "a", True), (decimal.Decimal("2.5"), 3.0, None)),
    )
    assert receipt.numbers() == (1.0, 2.5, 3.0)


def test_frozen() -> None:
    """Values cannot be changed after creation."""
    concept = values.Concept(path="glossary/pat", kind="Reference")
    with pytest.raises(dataclasses.FrozenInstanceError):
        concept.title = "changed"  # type: ignore[misc]
