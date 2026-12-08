# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: definitions over many tables, their lineage and its file."""

import dataclasses
import pathlib
import tempfile

import pytest

from groundwork.bundle import definition
from groundwork.bundle import okf
from groundwork.core import errors
from groundwork.core import values
from tests.bundle import sample

PACKS = pathlib.Path(__file__).resolve().parents[2] / "packs"
CATALOG = {
    "orders": ["id", "customer", "status", "amount"],
    "customers": ["id", "name", "segment"],
}
SQL = (
    "SELECT c.segment, SUM(o.amount) AS spend FROM orders AS o"
    " JOIN customers AS c ON o.customer = c.id"
    " WHERE o.status = 'done' GROUP BY c.segment"
)
TEXT = """---
type: Attested Computation
title: Spend by segment
description: Completed order value, by customer segment.
runtime: sqlite
computation: spend.sql
status: draft
---
# Spend by segment

Sums completed orders by the segment of the customer who placed them.
"""
RECORD = """x-groundwork-lineage:
  source: shop
  tables:
  - customers
  - orders
  columns:
  - customers.id
  - customers.segment
  - orders.amount
  - orders.customer
  - orders.status
  projected:
  - customers.segment
  - orders.amount
  filtered:
  - orders.status
  joined:
  - customers.id
  - orders.customer
  grouped:
  - customers.segment
  aggregated:
  - orders.amount
"""


def spend() -> values.Concept:
    """Reads the spend definition from its file text.

    Returns:
        The concept, with no lineage recorded yet.
    """
    concept = okf.decode("metrics/spend", TEXT)
    assert concept is not None
    return concept


def test_derive() -> None:
    """The lineage of the computation SQL is recorded in the file."""
    traced = definition.derive(spend(), SQL, CATALOG, "shop")
    written = okf.encode(traced, TEXT)
    assert written == TEXT.replace(
        "status: draft\n", "status: draft\n" + RECORD
    )
    assert traced.binding is None
    reread = okf.decode("metrics/spend", written)
    assert reread is not None
    assert definition.derive(reread, SQL, CATALOG, "shop") is reread
    assert okf.encode(reread, written) == written


def test_recorded() -> None:
    """The recorded lineage reads back as tables, columns and roles."""
    traced = definition.derive(spend(), SQL, CATALOG, "shop")
    found = definition.recorded(traced)
    assert found is not None
    assert found.tables == ("customers", "orders")
    assert found.joined == ("customers.id", "orders.customer")
    assert not found.ordered
    assert not found.joins and not found.filters
    assert definition.origin(traced) == "shop"


def test_changed() -> None:
    """New SQL replaces the record; the old one is never kept."""
    traced = definition.derive(spend(), SQL, CATALOG, "shop")
    narrowed = definition.derive(
        traced, "SELECT COUNT(*) FROM orders", CATALOG
    )
    assert narrowed.extensions[definition.KEY] == {"tables": ["orders"]}
    assert definition.origin(narrowed) == ""


def test_untraceable() -> None:
    """SQL that cannot be traced raises rather than record nothing."""
    for sql in (None, "", "SELECT ghost FROM orders", "SELECT FROM ("):
        with pytest.raises(errors.Invalid):
            definition.derive(spend(), sql, CATALOG)


def test_malformed() -> None:
    """A record that is not a mapping of name lists reads as none."""
    for record in (
        "orders",
        ["orders"],
        {"tables": "orders"},
        {"tables": ["orders", 3]},
    ):
        concept = dataclasses.replace(
            spend(), extensions={definition.KEY: record}
        )
        assert definition.recorded(concept) is None
        assert not definition.bindings(concept)
    odd = dataclasses.replace(
        spend(), extensions={definition.KEY: {"source": 3, "tables": []}}
    )
    assert definition.origin(odd) == ""
    assert definition.recorded(spend()) is None


def test_bindings() -> None:
    """A bound concept keeps its binding; a definition derives many."""
    bound = okf.decode("sales/orders", sample.ORDERS)
    assert bound is not None and bound.binding is not None
    assert definition.bindings(bound) == (bound.binding,)
    traced = definition.derive(spend(), SQL, CATALOG, "shop")
    assert definition.bindings(traced) == (
        values.Binding(source="shop", kind="table", name="customers"),
        values.Binding(source="shop", kind="table", name="orders"),
    )
    assert not definition.bindings(spend())


def test_dialect() -> None:
    """The runtime names the dialect when it is one Groundwork reads."""
    assert definition.dialect(spend()) == "sqlite"
    other = dataclasses.replace(spend(), extensions={"runtime": "spark"})
    assert definition.dialect(other) == "bigquery"
    assert definition.dialect(other, "sqlite") == "sqlite"


def test_statement() -> None:
    """SQL is inline or a file inside the bundle beside the concept."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder) / "bundle"
        (root / "metrics").mkdir(parents=True)
        (root / "metrics" / "spend.sql").write_text(SQL, encoding="utf-8")
        outside = pathlib.Path(folder) / "outside.sql"
        outside.write_text("SELECT 1", encoding="utf-8")
        concept = spend()
        assert definition.statement(concept, "computation", root) == SQL
        assert definition.statement(concept, "computation", None) is None
        assert definition.statement(concept, "attester", root) is None
        escape = dataclasses.replace(
            concept,
            extensions={"attester": {"resource": "../../outside.sql"}},
        )
        assert definition.statement(escape, "attester", root) is None
    inline = dataclasses.replace(concept, extensions={"computation": SQL})
    assert definition.statement(inline, "computation", None) == SQL


def test_packs() -> None:
    """Reading then writing every pack concept returns its text."""
    files = sorted(PACKS.rglob("*.md"))
    assert files
    for file in files:
        text = file.read_text(encoding="utf-8")
        path = file.relative_to(PACKS).with_suffix("").as_posix()
        concept = okf.decode(path, text)
        assert concept is not None, path
        assert okf.encode(concept, text) == text, path


def test_bundle() -> None:
    """Reading then writing each sample bundle file returns its text."""
    traced = okf.encode(definition.derive(spend(), SQL, CATALOG, "shop"), TEXT)
    for text in (sample.ROOT, sample.ORDERS, sample.PAT, TEXT, traced):
        concept = okf.decode("sample", text)
        if concept is not None:
            assert okf.encode(concept, text) == text
