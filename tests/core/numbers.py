# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the shared reading of numbers stated in answer text."""

from hypothesis import given
from hypothesis import strategies

from groundwork.core import numbers


def test_separators() -> None:
    """Western and Indian grouping both read as one number."""
    assert numbers.read("1,234,567.89 and 1,23,45,678") == (
        1234567.89,
        12345678.0,
    )
    assert numbers.read("1,2,3") == (1.0, 2.0, 3.0)


def test_negatives() -> None:
    """Parentheses, hyphens and the minus sign all negate."""
    assert numbers.read("(1,234) and -5 and −6 and $-7") == (
        -1234.0,
        -5.0,
        -6.0,
        -7.0,
    )
    assert numbers.read("(see note 5)") == (5.0,)
    assert numbers.read("( ₹ 12.50 )") == (-12.5,)


def test_symbols() -> None:
    """Currency and percent symbols are ignored."""
    assert numbers.read("€5, £6, ¥7, ₹8, $9 and 12.5%") == (
        5.0,
        6.0,
        7.0,
        8.0,
        9.0,
        12.5,
    )


def test_glued() -> None:
    """Digits glued to letters, such as fiscal years, are skipped."""
    assert numbers.read("FY2025 and Q4 grew 3.") == (3.0,)
    assert not numbers.read("No figures at all.")


def test_forms() -> None:
    """Leading points, exponents and sentence ends read correctly."""
    assert numbers.read("Rates: .5, 1.2e3 and +4. Done.") == (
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
    assert numbers.read(f"Total {value:,}.") == (float(value),)
    assert numbers.read(f"Loss ({value:,})") == (-float(value),)


def test_mentions() -> None:
    """Mentions keep their decimals and whether a percent followed."""
    assert numbers.scan("₹1,23,456.50 and ($12) and 4% in FY2025") == (
        numbers.Mention(123456.5, 2),
        numbers.Mention(-12.0, 0),
        numbers.Mention(4.0, 0, percent=True),
    )
    assert numbers.scan("1.25e1 and 1.5e-2") == (
        numbers.Mention(12.5, 1),
        numbers.Mention(0.015, 3),
    )
