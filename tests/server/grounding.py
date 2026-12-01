# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: the grounding check accepts only numbers from receipts."""

import decimal

from groundwork.core import values
from groundwork.server import grounding

RECEIPT = values.Receipt(
    source="warehouse",
    statement="SELECT",
    rows=((decimal.Decimal("1234.5678"), 0.125, -42, "FY2025", True),),
)


def test_read() -> None:
    """Numbers are read as a person would write them."""
    found = grounding.read("₹1,23,456.50 and ($12) and -3, 4% in FY2025")
    assert [statement.value for statement in found] == [
        123456.5,
        -12.0,
        -3.0,
        4.0,
    ]
    assert [statement.places for statement in found] == [2, 0, 0, 0]
    assert [statement.percent for statement in found] == [
        False,
        False,
        False,
        True,
    ]


def test_check() -> None:
    """Exact, rounded and percentage restatements of receipts pass."""
    for text in (
        "PAT was 1,234.5678.",
        "PAT was 1,234.57, about 1,235.",
        "Margin was 12.5% and the loss (42).",
        "Margin was 0.125; no other figures.",
        "No numbers here, only FY2025.",
    ):
        result = grounding.check(text, [RECEIPT])
        assert result.passed, text
        assert not result.unmatched
    assert grounding.check("ok", []).passed


def test_ungrounded() -> None:
    """Invented, mis-rounded or mis-signed numbers fail."""
    result = grounding.check("PAT was 1,234.6 and 1,240, loss 42.", [RECEIPT])
    assert not result.passed
    assert result.stated == (1234.6, 1240.0, 42.0)
    assert result.unmatched == (1240.0, 42.0)
    assert not grounding.check("12.5", [RECEIPT]).passed
    assert not grounding.check("PAT was 7.", []).passed


def test_rule() -> None:
    """The published rule says numbers come only from receipts."""
    assert (
        "every number in an answer must come from a receipt" in grounding.RULE
    )
    assert all(len(line) <= 72 for line in grounding.RULE.splitlines())
