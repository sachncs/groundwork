# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: reading a hint as the columns and formulas it names."""

import pytest
from sqlglot import exp

from groundwork.core import lineage
from groundwork.evaluation.bridge import hint

CATALOG = {
    "customers": ["id", "name", "status", "region", "NickName", "sex"],
    "orders": [
        "id",
        "customer",
        "amount",
        "state",
        "Gift Count",
        "Visits (Q1-Q4)",
    ],
    "notes": ["id", "text"],
}
GOLD = (
    "SELECT c.name, SUM(o.amount),"
    " CASE WHEN c.sex = 'F' THEN 1 ELSE 0 END"
    " FROM orders AS o JOIN customers AS c ON o.customer = c.id"
    " WHERE c.status = 1 AND o.state = 'D'"
    " AND c.region IN ('North Shore', 'South') AND c.NickName LIKE"
    ' \'%Ana%\' AND o."Gift Count" / o."Visits (Q1-Q4)" > 0.5'
    " AND c.name <> 'Nobody'"
    " AND o.amount > (SELECT AVG(amount) FROM orders WHERE state = 'X')"
    " GROUP BY c.name"
)


@pytest.fixture(name="reader")
def fixture() -> hint.Reader:
    """Builds a reader over the gold statement's tables.

    Returns:
        The reader.
    """
    return hint.Reader(lineage.trace(GOLD, CATALOG, "sqlite"), CATALOG)


def test_formulas(reader: hint.Reader) -> None:
    """Clauses, stating words and word functions are traced.

    Args:
        reader: The reader.
    """
    read = reader.read(
        "active refers to status = 1, open means state = 'O';"
        " total = SUM(amount) * 2. ignore this"
    )
    assert {
        "customers.status = 1",
        "orders.state = 'o'",
        "sum(orders.amount) * 2",
    } <= read.marks
    assert not read.reason
    assert reader.read("id = 3").marks == frozenset({"customers.id = 3"})
    divided = reader.read(
        "share = PRODUCT(RATIO(SUM(amount WHERE state = 'D'),"
        " COUNT(id)), 100%)"
    )
    assert "orders.state = 'd'" in divided.marks
    assert any("/" in mark for mark in divided.marks)
    spaced = reader.read("rate = `Gift Count` / `Visits (Q1-Q4)`")
    assert spaced.columns == frozenset(
        {"orders.Gift Count", "orders.Visits (Q1-Q4)"}
    )
    assert reader.read("big means amount > = 10").marks == frozenset(
        {"orders.amount >= 10"}
    )


def test_spans(reader: hint.Reader) -> None:
    """Comparisons and calls inside prose are traced on their own.

    Args:
        reader: The reader.
    """
    read = reader.read(
        "active ones refer to status = 1 in the table customers"
    )
    assert read.marks == frozenset({"customers.status = 1"})
    nested = reader.read(
        "the top refers to MAX(COUNT(nope)) and SUM(T1.amount) where"
        " region BETWEEN 'a' and 'b' or name IS NULL"
    )
    assert "sum(orders.amount)" in nested.marks
    assert "customers.region between 'a' and 'b'" in nested.marks
    assert "customers.name is null" in nested.marks
    assert reader.read("odd = COUNT(id WHERE nope = 1").reason


def test_values(reader: hint.Reader) -> None:
    """A value the gold compares a column with names that comparison.

    Args:
        reader: The reader.
    """
    assert reader.read("Delivered is coded 'D'.").marks == frozenset(
        {"orders.state = 'd'"}
    )
    assert reader.read("north shore is a region").marks == frozenset(
        {"customers.region in ('north shore', 'south')"}
    )
    assert reader.read("Ana is the nick name").marks == frozenset(
        {"customers.nickname like '%ana%'"}
    )
    assert reader.read("F stands for female").columns == frozenset(
        {"customers.sex"}
    )
    assert not reader.read("Nobody means no one").columns
    assert not reader.read("X marks the spot").marks
    assert not reader.read("d is a letter").marks


def test_names(reader: hint.Reader) -> None:
    """Identifiers, dotted names, acronyms and tables name columns.

    Args:
        reader: The reader.
    """
    assert reader.read("the person refers to NickName").columns == (
        frozenset({"customers.NickName"})
    )
    assert reader.read("look in customers.region").columns >= frozenset(
        {"customers.region"}
    )
    assert reader.read("the ID of a buyer").columns == frozenset(
        {"customers.id"}
    )
    assert reader.read("a buyer refers to customers").columns == frozenset(
        {"customers.*"}
    )
    assert reader.read("the q1-q4 visits of a shop").columns == (
        frozenset({"orders.Visits (Q1-Q4)"})
    )
    assert reader.read("Amounts mean money").columns == frozenset(
        {"orders.amount"}
    )


def test_reasons(reader: hint.Reader) -> None:
    """A hint that names nothing is unscored, with the reason.

    Args:
        reader: The reader.
    """
    assert reader.read("Nothing to see here.") == hint.Hint(reason=hint.PROSE)
    assert reader.read("'Zed' is a planet").reason == hint.UNRESOLVED
    assert reader.read("look in nope_column").reason == hint.UNRESOLVED
    assert reader.read("x = 2").reason == hint.UNRESOLVED


def test_marks() -> None:
    """What a statement computes drops bare columns and keeps tests."""
    catalog = {"t": ["a", "b"], "u": ["a"]}
    found = lineage.trace(
        "SELECT SUM(CASE WHEN t.a = 'x' THEN 1 ELSE 0 END), t.b"
        " FROM t JOIN u ON t.a = u.a WHERE t.b",
        catalog,
        "sqlite",
    )
    assert hint.formulas(found, "sqlite") == frozenset(
        {
            "sum(case when t.a = 'x' then 1 else 0 end)",
            "t.a = 'x'",
        }
    )
    assert not hint.compares(exp.EQ(this=exp.Literal.number(1)))
    odd = lineage.Lineage(
        tables=("t",),
        columns=("t.a",),
        filters=("((", "'a' = 'b'", "t.a LIKE '%%'", "u.b = 'x'"),
    )
    assert hint.formulas(odd, "sqlite") >= frozenset({"(("})
    assert not hint.Reader(odd, catalog).values


def test_text() -> None:
    """Helpers split, rewrite and balance hint text."""
    assert hint.close("(a(b)", 1) == -1
    assert hint.arguments("a, f(b, c), d") == ["a", "f(b, c)", "d"]
    assert list(hint.calls("f(a) g(b")) == [(0, 2, 4)]
    assert hint.rewrite("RATIO(a") == "RATIO(a"
    assert hint.rewrite("MAX(a)") == "MAX(a)"
    assert hint.rewrite("DIFF(a, b)") == "((a) - (b))"
    assert hint.rewrite("quotient(a, b, c)") == "((a) / (b) / (c))"
    assert hint.rewrite("TIMES(a, PLUS(b, c))") == "((a) * (((b) + (c))))"
    assert hint.clean("“x” ‘y’ T1.a < = 5%") == "\"x\" 'y' a <= 5"
    assert hint.balance(" f(a ") == "f(a)"
    assert not hint.sides("plain words")
    assert hint.sides("a = b = c") == ["b = c", "a"]
    assert hint.words("NickNames of Buyers") == frozenset(
        {"nick", "name", "of", "buyer"}
    )
    assert hint.squash("Visits (Q1-Q4)") == "visitsq1q4"
