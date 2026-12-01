# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: reading the numbers stated in answer text."""

from hypothesis import given
from hypothesis import strategies

from groundwork.evaluation import grounding


def test_separators() -> None:
    """Western and Indian grouping both read as one number."""
    assert grounding.numbers("1,234,567.89 and 1,23,45,678") == (
        1234567.89,
        12345678.0,
    )
    assert grounding.numbers("1,2,3") == (1.0, 2.0, 3.0)


def test_negatives() -> None:
    """Parentheses, hyphens and the minus sign all negate."""
    assert grounding.numbers("(1,234) and -5 and −6 and $-7") == (
        -1234.0,
        -5.0,
        -6.0,
        -7.0,
    )
    assert grounding.numbers("(see note 5)") == (5.0,)
    assert grounding.numbers("( ₹ 12.50 )") == (-12.5,)


def test_symbols() -> None:
    """Currency and percent symbols are ignored."""
    assert grounding.numbers("€5, £6, ¥7, ₹8, $9 and 12.5%") == (
        5.0,
        6.0,
        7.0,
        8.0,
        9.0,
        12.5,
    )


def test_glued() -> None:
    """Digits glued to letters, such as fiscal years, are skipped."""
    assert grounding.numbers("FY2025 and Q4 grew 3.") == (3.0,)
    assert not grounding.numbers("No figures at all.")


def test_forms() -> None:
    """Leading points, exponents and sentence ends read correctly."""
    assert grounding.numbers("Rates: .5, 1.2e3 and +4. Done.") == (
        0.5,
        1200.0,
        4.0,
    )


@given(strategies.integers(min_value=0, max_value=10**15))
def test_roundtrip(value: int) -> None:
    """Any whole number written with commas reads back, signed.

    Args:
        value: The number to write.
    """
    assert grounding.numbers(f"Total {value:,}.") == (float(value),)
    assert grounding.numbers(f"Loss ({value:,})") == (-float(value),)
