# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the budget judge."""

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import budget
from tests.conformance import judges
from tests.evaluation.judges import trial


def spending(*sizes: int) -> values.Answer:
    """Builds an answer whose receipts processed the given bytes.

    Args:
        *sizes: The bytes of each receipt.

    Returns:
        The answer.
    """
    receipts = tuple(
        values.Receipt(source="w", statement="SELECT", bytes=size)
        for size in sizes
    )
    return values.Answer(text="Done.", receipts=receipts)


def test_conformance() -> None:
    """Bytes summed over every receipt must fit the budget."""
    judges.verify(
        budget.Budget(),
        trial("budget", 1000),
        spending(600, 400),
        spending(600, 401),
    )


def test_invalid() -> None:
    """A budget that is not a number is a broken question."""
    with pytest.raises(errors.Invalid):
        budget.Budget().rule(trial("budget", "1 GB"), spending())
