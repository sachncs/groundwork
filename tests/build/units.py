# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: lifting reusable pieces out of a statement."""

import sqlite3
from collections.abc import Mapping, Sequence

import pytest

from groundwork.build import units
from groundwork.core import errors

SCHEMA: Mapping[str, Sequence[str]] = {
    "customers": ("id", "name", "segment", "status", "city", "region"),
    "orders": ("id", "customer", "amount", "tax", "status", "placed"),
    "regions": ("id", "label"),
}
KEYS = ("customers.id", "orders.id", "regions.id")
WAREHOUSE: Mapping[str, Sequence[str]] = {
    "acme.sales.orders": ("id", "customer", "amount", "status"),
    "acme.sales.customers": ("id", "segment"),
}


def pieces(sql: str) -> list[tuple[str, str]]:
    """Lists the kind and defining text of each piece of a statement.

    Args:
        sql: A statement over SCHEMA.

    Returns:
        Each unit's kind and text, in the order extracted.
    """
    found = units.extract(sql, SCHEMA, "sqlite", KEYS)
    return [(unit.kind, unit.text) for unit in found]


def test_subsets() -> None:
    """Each filter on one table is a subset; key lookups are not."""
    found = units.extract(
        "SELECT c.name FROM customers c WHERE c.status = 1"
        " AND city = 'Paris' AND c.id = 4",
        SCHEMA,
        "sqlite",
        KEYS,
    )
    assert [unit.text for unit in found] == [
        "customers.status = 1",
        "customers.city = 'Paris'",
    ]
    paris = found[1]
    assert paris.sql == (
        "SELECT * FROM customers WHERE customers.city = 'Paris'"
    )
    assert paris.tables == ("customers",)
    assert paris.columns == ("customers.city",)
    assert paris.literals == ("Paris",)


def test_oriented() -> None:
    """A comparison reads the same whichever side its column is on."""
    assert pieces(
        "SELECT name FROM customers WHERE 1 = status AND 3 < region"
    ) == pieces("SELECT name FROM customers WHERE status = 1 AND region > 3")
    assert pieces(
        "SELECT SUM(CASE WHEN 'done' = status THEN amount END) FROM orders"
    ) == [
        (
            "bucket",
            "SUM(CASE WHEN orders.status = 'done' THEN orders.amount END)",
        )
    ]
    assert pieces("SELECT name FROM customers WHERE region >= 2") == [
        ("subset", "customers.region >= 2")
    ]


def test_sorted() -> None:
    """Conditions an AND or an OR joins read the same in any order."""
    one = pieces(
        "SELECT name FROM customers WHERE (status IS NULL OR 0 = status)"
    )
    other = pieces(
        "SELECT name FROM customers WHERE (status = 0 OR status IS NULL)"
    )
    assert (
        one
        == other
        == [("subset", "customers.status = 0 OR customers.status IS NULL")]
    )
    assert pieces(
        "SELECT name FROM customers WHERE"
        " (city = 'Rome' AND (2 = region OR status = 1)) OR city = 'Oslo'"
    ) == [
        (
            "subset",
            "customers.city = 'Oslo' OR (customers.city = 'Rome'"
            " AND (customers.region = 2 OR customers.status = 1))",
        )
    ]


def test_paths() -> None:
    """The join pairs become one path, written the same either way."""
    one = units.extract(
        "SELECT o.id FROM orders o JOIN customers c ON o.customer = c.id"
        " JOIN regions r ON c.region = r.id",
        SCHEMA,
        "sqlite",
    )
    other = units.extract(
        "SELECT r.label FROM regions r JOIN customers c ON r.id = c.region"
        " JOIN orders o ON c.id = o.customer",
        SCHEMA,
        "sqlite",
    )
    assert one == other
    assert [unit.kind for unit in one] == ["path"]
    assert one[0].sql == (
        "SELECT * FROM customers JOIN orders ON customers.id ="
        " orders.customer JOIN regions ON customers.region = regions.id"
    )
    assert one[0].tables == ("customers", "orders", "regions")


def test_ratio() -> None:
    """A division is a ratio, even when a bucket feeds it."""
    assert pieces(
        "SELECT CAST(SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END)"
        " AS REAL) * 100 / COUNT(*) FROM orders"
    ) == [
        (
            "ratio",
            "CAST(SUM(CASE WHEN orders.status = 'done' THEN 1 ELSE 0 END)"
            " AS REAL) * 100 / COUNT(*)",
        )
    ]


def test_bucket() -> None:
    """A CASE is a bucket, and its labels are its literals."""
    found = units.extract(
        "SELECT CASE WHEN amount > 100 THEN 'big' ELSE 'small' END"
        " FROM orders",
        SCHEMA,
        "sqlite",
    )
    assert len(found) == 1
    bucket = found[0]
    assert bucket.kind == "bucket"
    assert bucket.literals == ("big", "small")
    assert bucket.sql.startswith("SELECT CASE WHEN orders.amount > 100")


def test_nested() -> None:
    """A CASE under a cast or an aggregate is still a bucket."""
    assert pieces(
        "SELECT CAST(CASE WHEN amount > 1 THEN 1 END AS TEXT) FROM orders"
    ) == [("bucket", "CAST(CASE WHEN orders.amount > 1 THEN 1 END AS TEXT)")]
    assert pieces(
        "SELECT SUM(CASE WHEN status = 'done' THEN amount END) FROM orders"
    ) == [
        (
            "bucket",
            "SUM(CASE WHEN orders.status = 'done' THEN orders.amount END)",
        )
    ]


def test_arithmetic() -> None:
    """Sums and products of columns are arithmetic."""
    assert pieces("SELECT amount + tax FROM orders") == [
        ("arithmetic", "orders.amount + orders.tax")
    ]


def test_aggregate() -> None:
    """An aggregate keeps the grain, joined through what it needs."""
    found = units.extract(
        "SELECT r.label, SUM(o.amount) FROM orders o"
        " JOIN customers c ON o.customer = c.id"
        " JOIN regions r ON r.id = c.region GROUP BY r.label",
        SCHEMA,
        "sqlite",
    )
    aggregate = found[-1]
    assert aggregate.kind == "aggregate"
    assert aggregate.text == "SUM(orders.amount) by regions.label"
    assert aggregate.sql == (
        "SELECT regions.label, SUM(orders.amount) FROM orders"
        " JOIN customers ON customers.id = orders.customer JOIN regions"
        " ON customers.region = regions.id GROUP BY regions.label"
    )
    assert aggregate.columns == ("orders.amount", "regions.label")


def test_ungrouped() -> None:
    """An aggregate without a grain, or a bare column, is no piece."""
    assert not pieces("SELECT SUM(amount), status FROM orders")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name FROM customers WHERE id IN"
        " (SELECT customer FROM orders WHERE amount > 100)",
        "SELECT o.id FROM orders o JOIN customers c ON o.customer = c.id"
        " AND o.amount > c.region",
        "SELECT a.name FROM customers a JOIN customers b"
        " ON a.region = b.region WHERE b.city = 'Paris'",
        "SELECT customer FROM orders GROUP BY customer" " HAVING COUNT(*) > 2",
        "SELECT RANK() OVER (ORDER BY amount) FROM orders",
        "SELECT id FROM orders WHERE status = ?",
    ],
)
def test_alone(sql: str) -> None:
    """Pieces that cannot stand alone are left out.

    Args:
        sql: A statement whose filters or outputs hold a subquery,
            span tables, read a table twice, aggregate, use a window
            or hold a placeholder.
    """
    kinds = {kind for kind, _ in pieces(sql)}
    assert kinds <= {"subset", "path"}
    assert all(
        "SELECT" not in text and "?" not in text and "COUNT" not in text
        for _, text in pieces(sql)
    )


def test_unjoined() -> None:
    """An expression over tables nothing joins is no piece."""
    assert not pieces("SELECT o.amount / r.id FROM orders o, regions r")


def test_dotted() -> None:
    """Dotted table names are written in full, and run as written."""
    found = units.extract(
        "SELECT c.segment, COUNT(o.id) FROM `acme.sales.orders` o"
        " JOIN acme.sales.customers c ON o.customer = c.id"
        " WHERE o.status = 'done' GROUP BY c.segment",
        WAREHOUSE,
    )
    assert [unit.kind for unit in found] == ["subset", "path", "aggregate"]
    subset, path, aggregate = found[0], found[1], found[2]
    assert subset.sql == (
        "SELECT * FROM acme.sales.orders"
        " WHERE acme.sales.orders.status = 'done'"
    )
    assert path.tables == ("acme.sales.customers", "acme.sales.orders")
    assert aggregate.text == (
        "COUNT(acme.sales.orders.id) by acme.sales.customers.segment"
    )


def test_runs() -> None:
    """Every piece is a query SQLite itself runs."""
    connection = sqlite3.connect(":memory:")
    for table, columns in SCHEMA.items():
        listed = ", ".join(columns)
        connection.execute(f"CREATE TABLE {table} ({listed})")
    found = units.extract(
        "SELECT r.label, AVG(o.amount * 2), CASE WHEN c.status = 1"
        " THEN 'on' END FROM orders o JOIN customers c"
        " ON o.customer = c.id JOIN regions r ON r.id = c.region"
        " WHERE o.status = 'done' GROUP BY r.label",
        SCHEMA,
        "sqlite",
    )
    assert {unit.kind for unit in found} == {
        "subset",
        "path",
        "arithmetic",
        "bucket",
    }
    for unit in found:
        connection.execute(unit.sql).fetchall()


def test_quoted() -> None:
    """Names that need quotes keep them."""
    schema = {"order lines": ("order id", "net value", "gross value")}
    found = units.extract(
        'SELECT "net value" / "gross value" FROM "order lines"',
        schema,
        "sqlite",
    )
    assert [unit.sql for unit in found] == [
        'SELECT "order lines"."net value" /'
        ' "order lines"."gross value" FROM "order lines"'
    ]


def test_keywords() -> None:
    """Names a keyword spells are quoted, so the SQL runs."""
    schema = {"lines": ("order", "line"), "notes": ("order", "line")}
    found = units.extract(
        'SELECT n.line FROM notes n JOIN lines l ON n."order" = l."order"'
        ' AND n.line = l.line WHERE l."order" > 1',
        schema,
        "sqlite",
    )
    assert [unit.text for unit in found] == [
        'lines."order" > 1',
        'lines.line = notes.line AND lines."order" = notes."order"',
    ]
    connection = sqlite3.connect(":memory:")
    for table, columns in schema.items():
        listed = ", ".join(f'"{column}"' for column in columns)
        connection.execute(f"CREATE TABLE {table} ({listed})")
    for unit in found:
        connection.execute(unit.sql).fetchall()


def test_parse() -> None:
    """Text that does not parse reads as nothing."""
    assert units.parse("SELECT (", "sqlite") is None


def test_graph() -> None:
    """A pair within one table links no tables."""
    assert not units.graph([("orders.id", "orders.customer")])


def test_invalid() -> None:
    """SQL the lineage cannot trace is refused, never read as empty."""
    with pytest.raises(errors.Invalid):
        units.extract("SELECT nothing FROM orders", SCHEMA, "sqlite")
