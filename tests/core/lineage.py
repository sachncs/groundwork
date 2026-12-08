# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: tracing the columns a statement reads back to their tables.

Besides worked examples, two witnesses outside this module check the
trace over a suite of statements. SQLite itself confirms that a
statement breaks when, and only when, a column its lineage holds is
dropped; and sqlglot's own lineage confirms the projected columns.
"""

import sqlite3
from collections.abc import Mapping, Sequence

import pytest
from sqlglot import exp
from sqlglot import lineage as sqllineage

from groundwork.core import errors
from groundwork.core import lineage

SCHEMA: Mapping[str, Sequence[str]] = {
    "orders": ("id", "customer", "total", "status", "placed"),
    "customers": ("id", "name", "manager", "region"),
    "regions": ("code", "label"),
}
WAREHOUSE: Mapping[str, Sequence[str]] = {
    "acme.sales.orders": ("id", "customer", "total", "status", "items"),
    "acme.sales.customers": ("id", "name"),
}
SUITE = (
    "SELECT o.total AS amount FROM orders o WHERE o.status = 'done'",
    "SELECT c.name, SUM(o.total) FROM orders o JOIN customers c"
    " ON o.customer = c.id GROUP BY c.name ORDER BY c.name",
    "WITH spend AS (SELECT customer, SUM(total) AS spent, MAX(placed)"
    " AS last FROM orders WHERE status = 'done' GROUP BY customer)"
    " SELECT c.name, s.spent FROM customers c JOIN spend s"
    " ON s.customer = c.id WHERE s.spent > 10",
    "SELECT d.amount FROM (SELECT total * 2 AS amount, status"
    " FROM orders) d WHERE d.status = 'done'",
    "SELECT c.name, (SELECT MAX(o.total) FROM orders o"
    " WHERE o.customer = c.id) AS top FROM customers c",
    "SELECT name FROM customers WHERE id IN"
    " (SELECT customer FROM orders WHERE total > 5)",
    "SELECT c.name FROM customers c WHERE EXISTS"
    " (SELECT 1 FROM orders o WHERE o.customer = c.id)",
    "SELECT e.name, m.name AS boss FROM customers e"
    " LEFT JOIN customers m ON e.manager = m.id",
    "SELECT id, ROW_NUMBER() OVER (PARTITION BY customer"
    " ORDER BY placed DESC) AS rank FROM orders",
    "SELECT id, CASE WHEN status = 'done' THEN total ELSE 0 END"
    " AS paid FROM orders",
    "SELECT name AS label FROM customers UNION ALL"
    " SELECT label FROM regions ORDER BY 1",
    "SELECT customer, COUNT(*) AS n FROM orders GROUP BY customer"
    " HAVING COUNT(*) > 2",
    "SELECT c.name, r.label FROM customers c, regions r"
    " WHERE c.region = r.code",
    "SELECT COUNT(*) FROM orders",
)


def trace(sql: str) -> lineage.Lineage:
    """Traces a statement over the SQLite schema.

    Args:
        sql: The statement.

    Returns:
        Its lineage.
    """
    return lineage.trace(sql, SCHEMA, "sqlite")


def runs(sql: str, schema: Mapping[str, Sequence[str]]) -> bool:
    """Reports whether SQLite runs a statement over a schema.

    Args:
        sql: The statement.
        schema: The tables to create, empty, before running it.

    Returns:
        True when the statement runs; False when SQLite rejects it.
    """
    with sqlite3.connect(":memory:") as connection:
        for table, columns in schema.items():
            fields = ", ".join(columns)
            connection.execute(f"CREATE TABLE {table} ({fields})")
        try:
            connection.execute(sql).fetchall()
        except sqlite3.OperationalError:
            return False
    return True


def test_witnessed() -> None:
    """Dropping a traced column, and only one, breaks the statement."""
    for sql in SUITE:
        found = trace(sql)
        assert runs(sql, SCHEMA), sql
        for table, columns in SCHEMA.items():
            for column in columns:
                kept = {
                    name: [field for field in fields if field != column]
                    if name == table
                    else fields
                    for name, fields in SCHEMA.items()
                }
                read = f"{table}.{column}" in found.columns
                assert runs(sql, kept) is not read, (sql, table, column)
            gone = {
                name: fields
                for name, fields in SCHEMA.items()
                if name != table
            }
            assert runs(sql, gone) is not (table in found.tables), sql


def test_agreed() -> None:
    """The parser's own lineage finds the same projected columns."""
    typed = {
        table: {column: "TEXT" for column in columns}
        for table, columns in SCHEMA.items()
    }
    for sql in SUITE:
        found = trace(sql)
        expected: set[str] = set()
        nodes = sqllineage.lineage(None, sql, typed, dialect="sqlite")
        assert isinstance(nodes, dict)
        for node in nodes.values():
            for leaf in node.walk():
                if leaf.downstream or not isinstance(leaf.source, exp.Table):
                    continue
                column = leaf.name.split(".")[-1]
                expected.add(f"{leaf.source.name}.{column}")
        assert set(found.projected) == expected, sql


def test_roles() -> None:
    """Each column is recorded under the part it plays."""
    found = trace(SUITE[1])
    assert found.tables == ("customers", "orders")
    assert found.projected == ("customers.name", "orders.total")
    assert found.joined == ("customers.id", "orders.customer")
    assert found.grouped == ("customers.name",)
    assert found.aggregated == ("orders.total",)
    assert found.ordered == ("customers.name",)
    assert not found.filtered
    assert found.joins == (("customers.id", "orders.customer"),)
    assert found.outputs == ("customers.name", "SUM(orders.total)")


def test_aliases() -> None:
    """Aliases resolve to their tables and leave no trace in text."""
    found = trace(SUITE[0])
    assert found.columns == ("orders.status", "orders.total")
    assert found.projected == ("orders.total",)
    assert found.filtered == ("orders.status",)
    assert found.filters == ("orders.status = 'done'",)
    assert found.outputs == ("orders.total",)
    ordered = trace("SELECT total AS amount FROM orders ORDER BY amount DESC")
    assert ordered.ordered == ("orders.total",)


def test_ctes() -> None:
    """Columns flow through a common table expression by name."""
    found = trace(SUITE[2])
    assert found.projected == ("customers.name", "orders.total")
    assert found.filtered == ("orders.status", "orders.total")
    assert found.grouped == ("orders.customer",)
    assert found.aggregated == ("orders.placed", "orders.total")
    assert found.joins == (("customers.id", "orders.customer"),)
    assert "orders.placed" in found.columns
    assert "orders.placed" not in found.projected
    assert found.filters == ("orders.status = 'done'", "s.spent > 10")
    assert found.outputs == ("customers.name", "s.spent")


def test_subqueries() -> None:
    """Derived tables, scalar, IN and EXISTS subqueries all resolve."""
    derived = trace(SUITE[3])
    assert derived.projected == ("orders.total",)
    assert derived.filtered == ("orders.status",)
    scalar = trace(SUITE[4])
    assert scalar.projected == ("customers.name", "orders.total")
    assert scalar.aggregated == ("orders.total",)
    assert scalar.joins == (("customers.id", "orders.customer"),)
    member = trace(SUITE[5])
    assert member.filtered == (
        "customers.id",
        "orders.customer",
        "orders.total",
    )
    assert member.filters[0] == "orders.total > 5"
    exists = trace(SUITE[6])
    assert exists.joins == (("customers.id", "orders.customer"),)
    assert exists.projected == ("customers.name",)


def test_selfjoin() -> None:
    """A self-join pairs two columns of one table, keeping aliases."""
    found = trace(SUITE[7])
    assert found.tables == ("customers",)
    assert found.joins == (("customers.id", "customers.manager"),)
    assert found.projected == ("customers.name",)
    assert found.outputs == ("e.name", "m.name")


def test_windows() -> None:
    """A window partitions like a group and orders like ORDER BY."""
    found = trace(SUITE[8])
    assert found.grouped == ("orders.customer",)
    assert found.ordered == ("orders.placed",)
    assert found.projected == (
        "orders.customer",
        "orders.id",
        "orders.placed",
    )
    assert found.outputs[1] == (
        "ROW_NUMBER() OVER (PARTITION BY orders.customer"
        " ORDER BY orders.placed DESC)"
    )
    summed = trace(
        "SELECT SUM(total) OVER (PARTITION BY customer) FROM orders"
    )
    assert summed.aggregated == ("orders.total",)
    assert summed.grouped == ("orders.customer",)


def test_cases() -> None:
    """Every column a CASE reads flows into its output."""
    found = trace(SUITE[9])
    assert found.projected == ("orders.id", "orders.status", "orders.total")
    assert found.outputs[1] == (
        "CASE WHEN orders.status = 'done' THEN orders.total ELSE 0 END"
    )


def test_unions() -> None:
    """A set operation pairs its branches' outputs by position."""
    found = trace(SUITE[10])
    assert found.projected == ("customers.name", "regions.label")
    assert found.ordered == ("customers.name", "regions.label")
    assert found.outputs == ("customers.name", "regions.label")
    nested = trace(
        "SELECT x FROM (SELECT id AS x FROM orders UNION"
        " SELECT code FROM regions) u"
    )
    assert nested.projected == ("orders.id", "regions.code")


def test_having() -> None:
    """Equality in HAVING filters; COUNT(*) reads no column."""
    found = trace(SUITE[11])
    assert found.filters == ("COUNT(*) > 2",)
    assert found.grouped == ("orders.customer",)
    assert not found.aggregated
    counted = trace(SUITE[13])
    assert counted.tables == ("orders",)
    assert not counted.columns
    assert counted.outputs == ("COUNT(*)",)


def test_implicit() -> None:
    """Columns equated in WHERE join, and filters ride in ON."""
    found = trace(SUITE[12])
    assert found.joins == (("customers.region", "regions.code"),)
    assert not found.filters
    joined = trace(
        "SELECT c.name FROM customers c JOIN regions r"
        " ON c.region = r.code AND (r.label = 'x' AND c.id > 1)"
    )
    assert joined.joins == (("customers.region", "regions.code"),)
    assert joined.filters == ("regions.label = 'x'", "customers.id > 1")
    assert joined.filtered == ("customers.id", "regions.label")
    same = trace("SELECT o.id FROM orders o WHERE o.id = o.customer")
    assert not same.joins
    assert same.filters == ("orders.id = orders.customer",)


def test_warehouse() -> None:
    """Warehouse names resolve in full or by their trailing parts."""
    found = lineage.trace(
        "SELECT c.name FROM `acme.sales.orders` o"
        " JOIN sales.customers c ON o.customer = c.id",
        WAREHOUSE,
    )
    assert found.tables == ("acme.sales.customers", "acme.sales.orders")
    assert found.joins == (
        ("acme.sales.customers.id", "acme.sales.orders.customer"),
    )
    assert found.outputs == ("acme.sales.customers.name",)
    starred = lineage.trace(
        "SELECT * EXCEPT (items) FROM acme.sales.orders", WAREHOUSE
    )
    assert "acme.sales.orders.items" not in starred.columns
    assert len(starred.projected) == 4
    unnested = lineage.trace(
        "SELECT o.id, item FROM acme.sales.orders o, UNNEST(o.items) item",
        WAREHOUSE,
    )
    assert unnested.columns == (
        "acme.sales.orders.id",
        "acme.sales.orders.items",
    )
    assert unnested.projected == ("acme.sales.orders.id",)


def test_spelling() -> None:
    """Names come back as the schema spells them."""
    found = lineage.trace(
        "select ORDERID from ORDERS", {"Orders": ["OrderId"]}, "sqlite"
    )
    assert found.columns == ("Orders.OrderId",)


def test_keywords() -> None:
    """Names a keyword spells are quoted, so the text parses again."""
    found = lineage.trace(
        'SELECT "order" FROM "select" WHERE "order" > 1',
        {"select": ["order"]},
        "sqlite",
    )
    assert found.filters == ('"select"."order" > 1',)
    assert found.outputs == ('"select"."order"',)
    table = '(SELECT 2 AS "order") AS "select"'
    sqlite3.connect(":memory:").execute(
        f"SELECT 1 FROM {table} WHERE {found.filters[0]}"
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT nope FROM orders",
        "SELECT o.nope FROM orders o",
        "SELECT id FROM orders, customers",
        "SELECT id FROM missing",
        "SELECT m.id FROM missing m",
    ],
)
def test_unknown(sql: str) -> None:
    """A column or table the schema lacks is refused, not dropped.

    Args:
        sql: A statement that names something the schema lacks.
    """
    with pytest.raises(errors.Invalid):
        trace(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "SELECT (",
        "SELEC id FROM orders",
        "SELECT 1; SELECT 2",
        "DELETE FROM orders",
    ],
)
def test_unparseable(sql: str) -> None:
    """Text that is not exactly one query is refused.

    Args:
        sql: Text that is not one query.
    """
    with pytest.raises(errors.Invalid):
        trace(sql)


def test_schema() -> None:
    """An unknown dialect or an inconsistent schema is refused."""
    with pytest.raises(errors.Invalid):
        lineage.trace("SELECT 1", SCHEMA, "nodialect")
    with pytest.raises(errors.Invalid):
        lineage.trace("SELECT 1", {"a.b.c.d": ["x"]})
    with pytest.raises(errors.Invalid):
        lineage.trace("SELECT x FROM a", {"a": ["x"], "d.b": ["y"]})
    with pytest.raises(errors.Invalid):
        lineage.trace(
            "SELECT x FROM b",
            {"one.b": ["x"], "two.b": ["x"], "c.d": ["z"]},
            "sqlite",
        )


def test_wide() -> None:
    """Only the tables a statement names resolve its columns.

    Tables it never names, however many columns they hold, change
    nothing in its lineage, and a common table expression's name is
    no table of the schema.
    """
    wide = dict(SCHEMA) | {
        f"extra{place}": tuple(f"c{column}" for column in range(50))
        for place in range(20)
    }
    for sql in SUITE:
        assert lineage.trace(sql, wide) == lineage.trace(sql, SCHEMA)
    catalog = lineage.Catalog(wide)
    tree = lineage.parse(SUITE[2], lineage.DIALECT)
    assert lineage.mentioned(tree, catalog) == {"orders", "customers"}
