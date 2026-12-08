# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the grounding judge."""

from groundwork.core import values
from groundwork.evaluation.judges import grounding
from tests.conformance import judges
from tests.evaluation.judges import trial

RECEIPT = values.Receipt(
    source="ledger",
    statement="SELECT pat, rows",
    rows=((1234.5678, 3), (0.1 + 0.2, "x")),
)


def stating(*numbers: float, text: str = "Here.") -> values.Answer:
    """Builds an answer that states numbers, backed by RECEIPT.

    Args:
        *numbers: The numbers the answer states.
        text: The answer text.

    Returns:
        The answer.
    """
    return values.Answer(text=text, numbers=numbers, receipts=(RECEIPT,))


def test_conformance() -> None:
    """Grounded numbers pass; one invented number fails."""
    judges.verify(
        grounding.Grounding(),
        trial("number", 3),
        stating(1234.57, 3, 0.3),
        stating(1234.57, 4),
    )


def test_listing() -> None:
    """Every ungrounded number is listed in the reason."""
    verdict = grounding.Grounding().rule(
        trial("number", 3), stating(3, 1234.58, 1e7)
    )
    assert verdict.reason == "ungrounded numbers: 1234.58, 10000000"


def test_silent() -> None:
    """An answer that states no number has nothing ungrounded."""
    verdict = grounding.Grounding().rule(
        trial("number", 3), values.Answer(text="No figures.")
    )
    assert verdict.passed
    assert verdict.reason == "every number is grounded"


def test_text() -> None:
    """Numbers in the text count when none are listed."""
    verdict = grounding.Grounding().rule(
        trial("number", 3), stating(text="It was 1,234.57 or 5.")
    )
    assert verdict.reason == "ungrounded numbers: 5"
