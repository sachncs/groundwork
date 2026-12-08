# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the extraction judge."""

import decimal

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import extraction
from tests.conformance import judges
from tests.evaluation.judges import result
from tests.evaluation.judges import trial

GOLD = [
    {"Line": "pat", "value": 12.5, "page": 4},
    {"Line": "revenue", "value": 100, "page": 3},
]
COLUMNS = ("line", "VALUE", "page")


def test_conformance() -> None:
    """Every labelled field must agree; one wrong value fails."""
    judges.verify(
        extraction.Extraction(),
        trial("extraction", GOLD, tolerance=0.01),
        result(
            ("revenue", decimal.Decimal("100.00"), 3),
            ("pat", 12.5, 4),
            columns=COLUMNS,
        ),
        result(("revenue", 100, 3), ("pat", 12.0, 4), columns=COLUMNS),
    )


def test_fields() -> None:
    """The reason counts agreeing fields and names the others."""
    verdict = extraction.Extraction().rule(
        trial("extraction", GOLD),
        result(("pat", 12.0, 5), columns=COLUMNS),
    )
    assert verdict.reason == (
        "1 of 6 fields agree; record 1: value, page;"
        " record 2: line, value, page"
    )


def test_empty() -> None:
    """With nothing extracted, every field is wrong."""
    verdict = extraction.Extraction().rule(
        trial("extraction", GOLD[:1]), values.Answer(text="None.")
    )
    assert verdict.reason == "0 of 3 fields agree; record 1: line, value, page"


def test_invalid() -> None:
    """Gold that does not list records is a broken question."""
    subject = extraction.Extraction()
    with pytest.raises(errors.Invalid):
        subject.rule(trial("extraction", "pat"), result())
    with pytest.raises(errors.Invalid):
        subject.rule(trial("extraction", ["pat"]), result())
