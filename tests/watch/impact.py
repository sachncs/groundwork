# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: finding the dependents of a change."""

import pathlib
import tempfile

from groundwork.core import values
from groundwork.watch import changes
from groundwork.watch import impact

CHANGE = changes.Change(
    kind=changes.Kind.STRUCTURE,
    source="warehouse",
    asset="acme.sales.orders",
    concept="sales/orders",
)
QUESTIONS = (
    ("top", "SELECT * FROM `acme`.`sales`.`orders` LIMIT 5"),
    ("short", "select count(*) from sales.orders"),
    ("other", "SELECT * FROM acme.sales.orderslog"),
    ("prefix", "SELECT * FROM x.acme.sales.ordersx"),
)


def test_mentions() -> None:
    """SQL names an asset in full or by a two-part suffix, whole."""
    assert impact.mentions("FROM `acme.sales.orders`", "acme.sales.orders")
    assert impact.mentions("FROM Sales.Orders o", "acme.sales.orders")
    assert not impact.mentions("FROM acme.sales.orders2", "acme.sales.orders")
    assert not impact.mentions("FROM orders", "acme.sales.orders")
    assert not impact.mentions("FROM x.sales.orders", "y.sales.orders.z")
    assert impact.mentions("FROM orders", "orders")
    assert not impact.mentions("FROM reorders", "orders")


def test_links() -> None:
    """Concepts that link to the changed concept depend on it."""
    customers = values.Concept(
        path="sales/customers", kind="Table", links=("sales/orders",)
    )
    alone = values.Concept(path="sales/refunds", kind="Table")
    itself = values.Concept(
        path="sales/orders", kind="Table", links=("sales/orders",)
    )
    found = impact.dependents(CHANGE, [customers, alone, itself])
    assert found.concepts == ("sales/customers",)
    assert found.change == CHANGE
    assert not found.questions


def test_joins() -> None:
    """Concepts whose joins target the changed concept depend on it."""
    lines = values.Concept(
        path="sales/lines",
        kind="Table",
        extensions={
            impact.JOINS: [
                "malformed",
                {"target": "sales/orders", "inferred": True},
            ]
        },
    )
    unrelated = values.Concept(
        path="sales/stores",
        kind="Table",
        extensions={impact.JOINS: [{"target": "sales/regions"}]},
    )
    odd = values.Concept(
        path="sales/odd", kind="Table", extensions={impact.JOINS: "x"}
    )
    found = impact.dependents(CHANGE, [lines, unrelated, odd])
    assert found.concepts == ("sales/lines",)


def test_metrics() -> None:
    """Metrics whose computation or attester SQL names the asset."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        (root / "metrics").mkdir()
        (root / "metrics" / "revenue.sql").write_text(
            "SELECT SUM(total) FROM `acme.sales.orders`", encoding="utf-8"
        )
        (root / "metrics" / "count.attest.sql").write_text(
            "SELECT COUNT(*) > 0 FROM sales.orders", encoding="utf-8"
        )
        (root / "secret.sql").write_text(
            "SELECT * FROM acme.sales.orders", encoding="utf-8"
        )
        revenue = values.Concept(
            path="metrics/revenue",
            kind="Attested Computation",
            extensions={"computation": "revenue.sql"},
        )
        count = values.Concept(
            path="metrics/count",
            kind="Attested Computation",
            extensions={
                "computation": "missing.sql",
                "attester": {"resource": "count.attest.sql"},
            },
        )
        inline = values.Concept(
            path="metrics/inline",
            kind="Attested Computation",
            extensions={"computation": "SELECT 1 FROM acme.sales.orders"},
        )
        escape = values.Concept(
            path="metrics/escape",
            kind="Attested Computation",
            extensions={"computation": "../../secret.sql", "attester": 3},
        )
        concepts = [revenue, count, inline, escape]
        found = impact.dependents(CHANGE, concepts, root=root)
        unread = impact.dependents(CHANGE, concepts)
    assert found.concepts == (
        "metrics/count",
        "metrics/inline",
        "metrics/revenue",
    )
    assert unread.concepts == ("metrics/inline",)


def test_questions() -> None:
    """Questions whose gold SQL names the asset depend on it."""
    found = impact.dependents(CHANGE, [], QUESTIONS)
    assert found.questions == ("top", "short")


def test_renamed() -> None:
    """A rename's dependents include those naming either asset."""
    rename = changes.Change(
        kind=changes.Kind.RENAMED,
        source="warehouse",
        asset="acme.sales.old",
        concept="sales/old",
        target="acme.sales.orders",
    )
    found = impact.dependents(rename, [], QUESTIONS)
    assert found.questions == ("top", "short")


def test_added() -> None:
    """An added asset has no concept, so only SQL can depend on it."""
    added = changes.Change(
        kind=changes.Kind.ADDED,
        source="warehouse",
        asset="acme.sales.orders",
        concept=None,
    )
    linked = values.Concept(
        path="sales/customers", kind="Table", links=("sales/orders",)
    )
    found = impact.dependents(added, [linked], QUESTIONS)
    assert not found.concepts
    assert found.questions == ("top", "short")
