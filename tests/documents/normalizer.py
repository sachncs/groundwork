# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: units, signs, periods and labels follow the pack's rules."""

import datetime
import decimal
from collections.abc import Mapping, Sequence

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import normalizer
from tests.documents import fakes

SIGNS = {"parentheses": "negative", "dashes": "zero"}
YEAR = "Year ended 31.03.2026"


def figure(
    label: str, text: str, heading: str = YEAR, unit: str = ""
) -> values.Figure:
    """Builds a figure on page one.

    Args:
        label: The printed label.
        text: The printed value.
        heading: The column heading.
        unit: The unit header.

    Returns:
        The figure.
    """
    return values.Figure(
        label=label, text=text, page=1, heading=heading, unit=unit
    )


def rules() -> normalizer.Normalizer:
    """Builds a normalizer over the finance pack's rules.

    Returns:
        The normalizer.
    """
    return normalizer.Normalizer(fakes.kind().rules)


def test_units() -> None:
    """Unit headers scale values; unknown headers mean units."""
    subject = rules()
    cases = {
        "(₹ in lakhs)": ("lakhs", 100000),
        "Rs. in Crore": ("crores", 10000000),
        "INR million": ("millions", 1000000),
        "in thousands": ("thousands", 1000),
        "Rs. in Lacs": ("lakhs", 100000),
        "(₹ in units)": ("units", 1),
    }
    for unit, (name, factor) in cases.items():
        assert subject.scale(unit) == (name, decimal.Decimal(factor))
    fact = subject.facts(
        [figure("Profit before tax", "1,234.50", unit="(₹ in lakhs)")],
        "acme",
        "standalone",
        "INR",
    )[0]
    assert fact.value == decimal.Decimal("123450000")
    assert fact.scale == "lakhs"


def test_unknown() -> None:
    """A header naming no known unit keeps its text as the scale."""
    subject = rules()
    assert subject.scale(" ₹ ") == ("₹", decimal.Decimal(1))
    assert subject.scale("(in bushels)") == (
        "(in bushels)",
        decimal.Decimal(1),
    )
    fact = subject.facts(
        [figure("Profit before tax", "1,200", unit="(in bushels)")],
        "acme",
        "standalone",
        "INR",
    )[0]
    assert fact.value == decimal.Decimal(1200)
    assert fact.scale == "(in bushels)"


def test_signs() -> None:
    """Commas, parentheses, minus signs and dashes parse as printed."""
    cases = {
        "1,23,456.78": "123456.78",
        "(1,234.50)": "-1234.50",
        "-12": "-12",
        "−7.5": "-7.5",
        "-": "0",
        "—": "0",
        " 42 ": "42",
    }
    for text, value in cases.items():
        assert normalizer.parse(text, SIGNS) == decimal.Decimal(value)
    for text in ("n.a.", "(12)x", "", "1.2.3"):
        with pytest.raises(errors.Invalid):
            normalizer.parse(text, SIGNS)
    with pytest.raises(errors.Invalid):
        normalizer.parse("(12)", {})
    with pytest.raises(errors.Invalid):
        normalizer.parse("-", {})


def test_periods() -> None:
    """Headings give span, start and end in several date styles."""
    subject = rules()
    cases = {
        "Quarter ended 31.12.2025 (Unaudited)": ("Q", (2025, 10, 1), 31),
        "Year ended 31st March, 2026": ("FY", (2025, 4, 1), 31),
        "Nine months ended December 31, 2025": ("9M", (2025, 4, 1), 31),
        "Half year ended 30-09-25": ("H", (2025, 4, 1), 30),
        "Three months ended 30 June 2025": ("Q", (2025, 4, 1), 30),
    }
    for heading, (span, start, last) in cases.items():
        period = subject.period(heading)
        assert period.span == span, heading
        assert period.start == datetime.date(*start), heading
        assert period.end.day == last, heading
        assert not period.derived
    american = normalizer.Normalizer(
        {
            "periods": {
                "dayfirst": False,
                "spans": [{"span": "Q", "months": 3, "cues": ["quarter"]}],
            }
        }
    )
    assert american.period("Quarter ended 03/31/2026").end == datetime.date(
        2026, 3, 31
    )
    assert normalizer.date("on 31.02.2026 or 30.13.2026", True) is None
    assert normalizer.shift(datetime.date(2026, 3, 31), 1) == datetime.date(
        2026, 2, 28
    )


def test_derived() -> None:
    """A fourth quarter, or a balancing column, is derived."""
    subject = rules()
    assert subject.period("Quarter ended 31.03.2026").derived
    assert subject.period("Quarter ended 31.12.2025 (balancing)").derived
    assert not subject.period("Quarter ended 31.12.2025").derived
    assert not subject.period(YEAR).derived


def test_labels() -> None:
    """Labels map to canonical lines and the chosen taxonomy."""
    figures = [
        figure("V. Profit / (Loss) before tax", "1,200"),
        figure("Total tax expense", "300"),
        figure("Net Profit for the period", "900"),
        figure("Non-controlling interests", "(10)"),
        figure("Other comprehensive income", "5"),
    ]
    facts = rules().facts(figures, "acme", "consolidated", "INR")
    assert [fact.line for fact in facts] == ["pbt", "tax", "pat", "minority"]
    assert facts[0].element == "ind-as:ProfitBeforeTax"
    assert facts[3].value == decimal.Decimal(-10)
    assert facts[0].text == "1,200" and facts[0].page == 1
    assert facts[0].basis == "consolidated" and facts[0].currency == "INR"
    ifrs = normalizer.Normalizer(fakes.kind().rules, "ifrs")
    first = ifrs.facts(figures[:1], "acme", "consolidated", "INR")[0]
    assert first.element == "ifrs-full:ProfitLossBeforeTax"
    assert normalizer.canonical("a) Current tax") == "current tax"


def test_malformed() -> None:
    """Unreadable headings and malformed rules raise Invalid."""
    subject = rules()
    for heading in ("Year ended", "As at 31.03.2026", "Period 31.02.2026"):
        with pytest.raises(errors.Invalid):
            subject.period(heading)
    broken: Sequence[Mapping[str, object]] = (
        {"units": {"lakhs": "many"}},
        {"units": []},
        {"lines": {"pat": "labels"}},
        {"lines": {"pat": {"labels": "profit"}}},
        {"lines": {"pat": {"labels": ["x"]}, "pbt": {"labels": ["x"]}}},
        {"periods": {"spans": "Q"}},
        {"periods": {"spans": ["Q"]}},
        {"periods": {"spans": [{"span": "Q", "months": "3"}]}},
    )
    for node in broken:
        subject = normalizer.Normalizer(node)
        with pytest.raises(errors.Invalid):
            subject.scale("in lakhs")
            subject.lines()
            subject.period(YEAR)
