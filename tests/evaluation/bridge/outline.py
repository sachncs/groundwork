# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the part of a schema an arm shows, whole or as reached."""

from groundwork.core import values
from groundwork.evaluation.bridge import outline

CUSTOMERS = values.Asset(
    source="shop",
    name="customers",
    kind="table",
    columns=(
        values.Column("id", "INTEGER", key=True),
        values.Column("name", "TEXT"),
        values.Column("region", "TEXT"),
    ),
)
ORDERS = values.Asset(
    source="shop",
    name="order",
    kind="table",
    columns=(
        values.Column("id", "INTEGER", key=True),
        values.Column("customer", "INTEGER"),
        values.Column("amount", "REAL"),
        values.Column("note", ""),
    ),
    references=(values.Reference("customer", "customers", "id"),),
)
REGIONS = values.Asset(
    source="shop",
    name="regions",
    kind="table",
    columns=(values.Column("code", "TEXT"), values.Column("label", "TEXT")),
)
ASSETS = (CUSTOMERS, ORDERS, REGIONS)


def test_schema() -> None:
    """Odd names are quoted, and keys and references are declared."""
    assert outline.schema([ORDERS]) == (
        'CREATE TABLE "order" (\n'
        "  id INTEGER,\n"
        "  customer INTEGER,\n"
        "  amount REAL,\n"
        "  note,\n"
        "  PRIMARY KEY (id),\n"
        "  FOREIGN KEY (customer) REFERENCES customers (id)\n"
        ");"
    )
    assert outline.line(REGIONS) == (
        "CREATE TABLE regions (code TEXT, label TEXT);"
    )


def test_sighted() -> None:
    """Only reached tables show: their columns, keys and joins."""
    alone = outline.sighted(ASSETS, {"order.amount"})
    assert [asset.name for asset in alone] == ["order"]
    assert [column.name for column in alone[0].columns] == ["id", "amount"]
    assert not alone[0].references
    both = outline.sighted(ASSETS, {"order.amount", "customers.*"})
    assert [asset.name for asset in both] == ["customers", "order"]
    assert [column.name for column in both[0].columns] == ["id"]
    assert [column.name for column in both[1].columns] == [
        "id",
        "customer",
        "amount",
    ]
    assert both[1].references == ORDERS.references
    assert not outline.sighted(ASSETS, set())
    assert not outline.drawn(ASSETS, {"absent.x"})
    drawn = outline.drawn(ASSETS, {"order.amount", "customers.*"})
    assert drawn.splitlines() == [
        "CREATE TABLE customers (id INTEGER, PRIMARY KEY (id));",
        'CREATE TABLE "order" (id INTEGER, customer INTEGER, amount REAL,'
        " PRIMARY KEY (id), FOREIGN KEY (customer) REFERENCES customers"
        " (id));",
    ]
    assert outline.covers(outline.sighted(ASSETS, {"order.amount"})) == {
        "order.*",
        "order.id",
        "order.amount",
    }
    assert outline.size(drawn) == len(drawn.split())


def test_grown() -> None:
    """A text reaches what it names, and only what is new is drawn."""
    text = "Read `amount` in order, then the customers table."
    reached = outline.named(text, ASSETS)
    assert reached == {"order.*", "order.amount", "customers.*"}
    assert outline.named("the orders", ASSETS) == set()
    first = outline.grown(ASSETS, set(), reached)
    assert first == outline.drawn(ASSETS, reached)
    assert not outline.grown(ASSETS, reached, reached)
    later = outline.grown(ASSETS, reached, {"customers.region"})
    assert later == "CREATE TABLE customers (region TEXT);"
    joined = outline.grown(
        ASSETS, {"order.amount"}, {"customers.name", "customers.*"}
    )
    assert joined.splitlines() == [
        "CREATE TABLE customers (id INTEGER, name TEXT, PRIMARY KEY (id));",
        'CREATE TABLE "order" (customer INTEGER, FOREIGN KEY (customer)'
        " REFERENCES customers (id));",
    ]
