# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every class a failure can fall into."""

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evolve import classify
from tests.evolve import failure

Class = classify.Class
TABLES = ("sales/orders", "sales/customers")
TRUTH = classify.Truth(
    tables=TABLES,
    joins=("orders.customer = customers.id",),
    sources=("warehouse",),
)
RIGHT = (
    "SELECT c.name, COUNT(*) FROM sales.orders AS o"
    " JOIN sales.customers AS c ON c.id = o.customer GROUP BY c.name"
)
WRONG = (
    "SELECT c.name, COUNT(*) FROM sales.orders AS o"
    " JOIN sales.customers AS c ON c.id = o.id GROUP BY c.name"
)


def answer(statement: str = RIGHT) -> values.Answer:
    """Builds an answer whose final statement is given.

    Args:
        statement: The final SQL.

    Returns:
        The answer, holding the statement only in its receipt.
    """
    receipt = values.Receipt(source="warehouse", statement=statement)
    return values.Answer(text="Done.", receipts=(receipt,))


def rule(
    given: values.Answer | None,
    retrieved: tuple[str, ...] = TABLES,
    used: tuple[str, ...] = TABLES,
    truth: classify.Truth = TRUTH,
) -> Class:
    """Classifies a failure against the shared truth.

    Args:
        given: The answer, or None for an agent error.
        retrieved: The paths search returned.
        used: The paths the agent used.
        truth: What the gold rests on.

    Returns:
        The class.
    """
    return classify.classify(
        failure(), given, truth, retrieved, used, ("warehouse",)
    )


def test_coverage() -> None:
    """Gold that reads an unconfigured source is a coverage gap."""
    truth = classify.Truth(tables=TABLES, sources=("crm",))
    assert rule(None, truth=truth) == Class.COVERAGE
    found = classify.classify(failure(), None, truth, (), ())
    assert found == Class.AGENT


def test_agent() -> None:
    """No answer at all means the agent errored or timed out."""
    assert rule(None) == Class.AGENT


def test_retrieval() -> None:
    """A gold table search never returned is a retrieval miss."""
    assert rule(answer(), retrieved=("sales/orders",)) == Class.RETRIEVAL


def test_ranking() -> None:
    """A gold table returned but not used is a ranking failure."""
    assert rule(answer(), used=("sales/orders",)) == Class.RANKING


def test_join() -> None:
    """The right tables with a different join is a join error."""
    assert rule(answer(WRONG)) == Class.JOIN
    assert rule(answer("SELECT COUNT(*) FROM sales.orders")) == Class.JOIN
    assert rule(values.Answer(text="Done.")) == Class.JOIN


def test_metric() -> None:
    """The right tables and join with a wrong result is a metric gap."""
    assert rule(answer()) == Class.METRIC
    final = values.Answer(
        text="Done.", statement=RIGHT.replace("COUNT", "SUM")
    )
    assert rule(final) == Class.METRIC
    using = classify.Truth(tables=TABLES, joins=("a.customer = b.customer",))
    statement = "SELECT * FROM a JOIN b USING (customer) WHERE x = 1"
    assert rule(answer(statement), truth=using) == Class.METRIC


def test_joins() -> None:
    """Joins compare by the columns they equate, not by aliases."""
    assert classify.joins(
        "SELECT * FROM a JOIN b ON (`a`.x = b.y AND a.z = b.w)"
        " LEFT JOIN c USING (k, , m) WHERE a.q = 1"
    ) == {("x", "y"), ("w", "z"), ("k", "k"), ("m", "m")}


def test_passed() -> None:
    """A passing verdict has no failure class."""
    with pytest.raises(errors.Invalid, match="passed"):
        classify.classify(failure(passed=True), answer(), TRUTH, (), ())
