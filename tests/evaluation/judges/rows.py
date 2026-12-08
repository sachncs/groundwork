# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the rows judge and the cell comparisons it shares."""

import datetime
import decimal

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import rows
from tests.conformance import judges
from tests.evaluation.judges import result
from tests.evaluation.judges import trial

GOLD = [["north", 10], ["south", 20]]


def test_conformance() -> None:
    """Row and column order are ignored; a missing row fails."""
    judges.verify(
        rows.Rows(),
        trial("rows", GOLD),
        result((20, "south"), (10.0, "north")),
        result((10, "north"), (20, "east")),
    )


def test_ordered() -> None:
    """Gold marked ordered fails rows in another order."""
    subject = rows.Rows()
    gold = {"rows": GOLD, "ordered": True}
    assert subject.rule(
        trial("rows", gold), result(("north", 10), ("south", 20))
    ).passed
    verdict = subject.rule(
        trial("rows", gold), result(("south", 20), ("north", 10))
    )
    assert not verdict.passed
    assert verdict.reason == "missing row ('north', 10)"


def test_columns() -> None:
    """Named gold columns pick answer columns by name, any case."""
    gold = {"rows": [["north", 10]], "columns": ["region", "total"]}
    answer = result((10, "north", "x"), columns=("TOTAL", "Region", "y"))
    assert rows.Rows().rule(trial("rows", gold), answer).passed


def test_tolerance() -> None:
    """Numbers agree within the gold tolerance and no further."""
    subject = rows.Rows()
    near = result(("north", 10.004), ("south", 20))
    far = result(("north", 10.02), ("south", 20))
    assert subject.rule(trial("rows", GOLD, tolerance=0.01), near).passed
    assert not subject.rule(trial("rows", GOLD, tolerance=0.01), far).passed


def test_count() -> None:
    """A different number of rows fails with both counts."""
    verdict = rows.Rows().rule(trial("rows", GOLD), result(("north", 10)))
    assert verdict.reason == "expected 2 rows, got 1"


def test_empty() -> None:
    """An answer with no data call has no rows."""
    verdict = rows.Rows().rule(trial("rows", GOLD), values.Answer(text="?"))
    assert not verdict.passed
    assert verdict.reason == "the answer has no result rows"


def test_invalid() -> None:
    """Gold that lists no rows is a broken question."""
    with pytest.raises(errors.Invalid):
        rows.Rows().rule(trial("rows", "north"), result())
    with pytest.raises(errors.Invalid):
        rows.Rows().rule(trial("rows", {"columns": ["a"]}), result())


def test_scalar() -> None:
    """A lone gold scalar is a one-cell row."""
    assert rows.Rows().rule(trial("rows", [1, 2]), result((2,), (1,))).passed


def test_final() -> None:
    """The final statement's receipt is the result; attesters never."""
    first = values.Receipt(source="w", statement="A", rows=((1,),))
    second = values.Receipt(source="w", statement="B", rows=((2,),))
    check = values.Receipt(source="attester", statement="m", rows=((True,),))
    answer = values.Answer(
        text="1", receipts=(first, second, check), statement="A"
    )
    assert rows.final(answer) == first
    answer = values.Answer(text="2", receipts=(first, second, check))
    assert rows.final(answer) == second
    assert rows.final(values.Answer(text="none", receipts=(check,))) is None


def test_agree() -> None:
    """Dates match ISO text, decimals match floats, flags stay apart."""
    assert rows.agree(datetime.date(2025, 3, 31), "2025-03-31", 0.0)
    assert rows.agree(decimal.Decimal("1.50"), 1.5, 0.0)
    assert not rows.agree(True, 1, 0.0)
    assert not rows.agree("north", "south", 0.0)
    assert rows.numeric(decimal.Decimal(1)) and not rows.numeric(False)


def test_mixed() -> None:
    """Rows of mixed types sort stably when columns are unnamed."""
    answer = result((None, 1, "a"), ("b", 2.5, True))
    gold = [["a", None, 1], [True, "b", 2.5]]
    assert rows.Rows().rule(trial("rows", gold), answer).passed
