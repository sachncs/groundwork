# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: telling whether a statement sees the codes that moved."""

import sqlglot
from sqlglot import exp

from groundwork.core import lineage
from groundwork.sources import sqlite
from groundwork.watch import changes
from groundwork.watch import codes

CATALOG = {
    "orders": ["id", "status", "customer", "total"],
    "customers": ["id", "status", "name"],
}
STATUS = changes.Recoding(
    "status",
    kept=tuple(sorted(codes.code(value) for value in ("paid", 1, "2"))),
    moved=(codes.code("due"),),
)


def sees(sql: str) -> bool:
    """Tells whether a statement sees the orders' moved statuses.

    Args:
        sql: A statement in SQLite's dialect.

    Returns:
        Whether it may see the codes that moved.
    """
    found = lineage.trace(sql, CATALOG, "sqlite")
    return codes.sees(sql, "Orders.Status", STATUS, found, "sqlite")


def literal(sql: str) -> exp.Expr:
    """Parses one literal expression.

    Args:
        sql: The expression.

    Returns:
        Its syntax tree.
    """
    return sqlglot.parse_one(sql, read="sqlite")


def test_code() -> None:
    """A value is coded as a sketch codes it."""
    for value in ("paid", 1, 2.5):
        sketch = sqlite.summarize("status", [(value, 1)])
        assert sketch.codes == ((codes.code(value), 1),)


def test_forms() -> None:
    """A literal meets a column as text or as a number."""
    assert codes.forms(literal("'paid'")) == ["paid"]
    assert codes.forms(literal("'2'")) == ["2", 2.0, 2]
    assert codes.forms(literal("2.5")) == ["2.5", 2.5]
    assert codes.forms(literal("-3")) == ["-3", -3.0, -3]
    assert not codes.forms(literal("status"))
    assert not codes.forms(literal("NULL"))


def test_kept() -> None:
    """A literal is kept when some form is and none moved."""
    assert codes.kept(literal("'paid'"), STATUS)
    assert codes.kept(literal("1"), STATUS)
    assert codes.kept(literal("2"), STATUS)
    assert not codes.kept(literal("'due'"), STATUS)
    assert not codes.kept(literal("'void'"), STATUS)
    assert not codes.kept(literal("UPPER('paid')"), STATUS)


def test_compared() -> None:
    """Comparing with kept values only gives every row its old truth."""
    assert not sees("SELECT id FROM orders WHERE status = 'paid'")
    assert not sees("SELECT id FROM orders o WHERE 'paid' <> o.status")
    assert not sees("SELECT id FROM orders WHERE status NOT IN (1, '2')")
    assert not sees(
        "SELECT SUM(CASE WHEN status = 'paid' THEN total END) FROM orders"
    )
    assert not sees("SELECT COUNT(*) FROM orders WHERE status = 1")


def test_seen() -> None:
    """Any other reading may see the values that moved."""
    assert sees("SELECT id FROM orders WHERE status = 'due'")
    assert sees("SELECT id FROM orders WHERE status IN ('paid', 'void')")
    assert sees("SELECT id FROM orders WHERE status IN (SELECT 'paid')")
    assert sees("SELECT id FROM orders WHERE status LIKE 'p%'")
    assert sees("SELECT id FROM orders WHERE UPPER(status) = 'PAID'")
    assert sees("SELECT status FROM orders WHERE status = 'paid'")
    assert sees("SELECT * FROM orders WHERE status = 'paid'")
    assert sees("SELECT COUNT(*) FROM orders GROUP BY status")
    assert sees("SELECT id FROM orders ORDER BY status")
    assert sees("SELECT id FROM orders WHERE status = customer")
    broken = "SELECT id FROM orders WHERE ("
    assert codes.sees(
        broken, "orders.status", STATUS, lineage.Lineage(), "sqlite"
    )


def test_namesake() -> None:
    """A column of another table with the same name counts too."""
    assert sees(
        "SELECT c.status FROM orders o JOIN customers c"
        " ON o.customer = c.id WHERE o.status = 'paid'"
    )
