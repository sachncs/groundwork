# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: finding the dependents of a change."""

import dataclasses
import pathlib
import tempfile

from groundwork.bundle import definition
from groundwork.core import values
from groundwork.watch import changes
from groundwork.watch import codes
from groundwork.watch import impact
from groundwork.watch import schema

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


COLUMNS = (
    values.Column(name="id", kind="INT64"),
    values.Column(name="customer", kind="INT64"),
    values.Column(name="total", kind="NUMERIC"),
    values.Column(name="status", kind="STRING"),
)
ORDERS = values.Concept(
    path="sales/orders",
    kind="BigQuery Table",
    binding=values.Binding(
        source="warehouse", kind="table", name="acme.sales.orders"
    ),
    body=schema.update("# Orders\n", COLUMNS),
)
CUSTOMERS = values.Concept(
    path="sales/customers",
    kind="BigQuery Table",
    binding=values.Binding(
        source="warehouse", kind="table", name="acme.sales.customers"
    ),
    body=schema.update(
        "# Customers\n",
        (
            values.Column(name="id", kind="INT64"),
            values.Column(name="name", kind="STRING"),
        ),
    ),
)
GOLD = (
    ("paid", "SELECT SUM(total) FROM acme.sales.orders WHERE status = 'p'"),
    ("count", "SELECT COUNT(*) FROM `acme.sales.orders`"),
    (
        "names",
        "WITH o AS (SELECT customer FROM sales.orders)"
        " SELECT c.name FROM o JOIN sales.customers c ON o.customer = c.id",
    ),
    ("people", "SELECT name FROM acme.sales.customers"),
    ("broken", "SELECT total FROM acme.sales.orders WHERE ("),
    ("ghost", "SELECT ghost FROM acme.sales.orders"),
)


def altered(*columns: values.Column) -> changes.Change:
    """Builds a structure change whose survey holds given columns.

    Args:
        *columns: The columns the source holds now.

    Returns:
        The change to the orders table.
    """
    return changes.Change(
        kind=changes.Kind.STRUCTURE,
        source="warehouse",
        asset="acme.sales.orders",
        concept="sales/orders",
        surveyed=values.Asset(
            source="warehouse",
            name="acme.sales.orders",
            kind="table",
            columns=columns,
        ),
    )


def asked(change: changes.Change) -> tuple[str, ...]:
    """Lists the gold questions a change reaches.

    Args:
        change: The change.

    Returns:
        The names of the questions that depend on it.
    """
    found = impact.dependents(change, [ORDERS, CUSTOMERS], GOLD)
    return found.questions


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


def test_dropped() -> None:
    """A dropped column reaches only statements that read it."""
    change = altered(*(c for c in COLUMNS if c.name != "status"))
    found = impact.dependents(change, [ORDERS, CUSTOMERS], GOLD)
    assert found.columns == ("acme.sales.orders.status",)
    assert found.questions == ("paid", "broken", "ghost")


def test_retyped() -> None:
    """A retyped column reaches statements reading it through a CTE."""
    retyped = values.Column(name="customer", kind="STRING")
    change = altered(
        *(retyped if c.name == "customer" else c for c in COLUMNS)
    )
    assert asked(change) == ("names", "broken", "ghost")


def test_widened() -> None:
    """An added column reaches every statement that reads the table."""
    extra = values.Column(name="placed", kind="DATE")
    change = altered(*COLUMNS, extra)
    found = impact.dependents(change, [ORDERS, CUSTOMERS], GOLD)
    assert not found.columns
    assert found.questions == ("paid", "count", "names", "broken", "ghost")


def test_unchanged() -> None:
    """A structure change no column shows reaches no statement.

    Its columns stand as recorded, so only keys or references
    moved. Reordered columns change what a star selects, and a
    change with no survey or schema table cannot be told by its
    columns: both reach the whole table.
    """
    assert not asked(altered(*COLUMNS))
    change = altered(*reversed(COLUMNS))
    assert asked(change) == ("paid", "count", "names", "broken", "ghost")
    bare = dataclasses.replace(change, surveyed=None)
    assert asked(bare) == asked(change)
    plain = values.Concept(
        path="sales/orders", kind="BigQuery Table", binding=ORDERS.binding
    )
    found = impact.dependents(change, [plain, CUSTOMERS], GOLD)
    assert found.questions == ("paid", "count", "names", "broken", "ghost")


def test_renamedcolumn() -> None:
    """A renamed column reaches statements naming it, not a star."""
    state = values.Column(name="state", kind="STRING")
    change = altered(*COLUMNS[:3], state)
    starred = (
        ("paid", GOLD[0][1]),
        ("all", "SELECT * FROM acme.sales.orders"),
        ("quoted", "SELECT `Status` FROM acme.sales.orders"),
    )
    found = impact.dependents(change, [ORDERS], starred)
    assert found.columns == ("acme.sales.orders.status",)
    assert found.questions == ("paid", "quoted")
    dropped = altered(*COLUMNS[:3])
    assert impact.dependents(dropped, [ORDERS], starred).questions == (
        "paid",
        "all",
        "quoted",
    )


def test_shadowed() -> None:
    """A column added beside a dropped one reaches SQL naming it bare.

    Where a bare name meant a column of another table, it may now be
    ambiguous or read the added column instead.
    """
    name = values.Column(name="name", kind="STRING")
    change = altered(*COLUMNS[:3], values.Column("placed", "DATE"), name)
    found = impact.dependents(change, [ORDERS, CUSTOMERS], GOLD)
    assert found.columns == ("acme.sales.orders.status",)
    assert found.questions == ("paid", "people", "broken", "ghost")


def test_meaning() -> None:
    """A meaning change reaches the columns whose description moved."""
    described = (
        values.Column("id", "INT64", description="The order."),
        values.Column("customer", "INT64", description="Who " + "x" * 9),
        *COLUMNS[2:],
    )
    orders = dataclasses.replace(
        ORDERS, body=schema.update("# Orders\n", described)
    )
    cut = dataclasses.replace(
        orders,
        body=orders.body.replace("x" * 9, "x" * 4),
    )
    now = (
        described[0],
        values.Column("customer", "INT64", description="Who  " + "x" * 9),
        values.Column("total", "NUMERIC"),
        values.Column("status", "STRING", description="Paid or not."),
    )
    change = dataclasses.replace(altered(*now), kind=changes.Kind.MEANING)
    found = impact.dependents(change, [cut, CUSTOMERS], GOLD)
    assert found.columns == ("acme.sales.orders.status",)
    assert found.questions == ("paid", "broken", "ghost")
    gone = dataclasses.replace(altered(*now[:3]), kind=changes.Kind.MEANING)
    assert impact.dependents(gone, [orders], GOLD).columns == (
        "acme.sales.orders.status",
    )
    same = dataclasses.replace(altered(*described), kind=changes.Kind.MEANING)
    whole = impact.dependents(same, [orders, CUSTOMERS], GOLD)
    assert not whole.columns
    assert whole.questions == ("paid", "count", "names", "broken", "ghost")


def test_recoded() -> None:
    """A recoded column reaches statements that may see its moves."""
    recoding = changes.Recoding(
        "status", (codes.code("p"),), (codes.code("v"),)
    )
    change = changes.Change(
        kind=changes.Kind.REDEFINED,
        source="warehouse",
        asset="acme.sales.orders",
        concept="sales/orders",
        columns=("status",),
        codes=(recoding,),
    )
    voided = (
        *GOLD,
        ("void", "SELECT id FROM acme.sales.orders WHERE status = 'v'"),
    )
    found = impact.dependents(change, [ORDERS, CUSTOMERS], voided)
    assert found.questions == ("broken", "ghost", "void")
    uncoded = dataclasses.replace(change, codes=())
    found = impact.dependents(uncoded, [ORDERS, CUSTOMERS], voided)
    assert found.questions == ("paid", "broken", "ghost", "void")


def test_removed() -> None:
    """A removed table reaches every statement that reads it."""
    change = changes.Change(
        kind=changes.Kind.REMOVED,
        source="warehouse",
        asset="acme.sales.customers",
        concept="sales/customers",
    )
    found = impact.dependents(change, [ORDERS, CUSTOMERS], GOLD)
    assert found.questions == ("names", "people")
    assert not found.concepts


def test_claims() -> None:
    """A broken claim reaches only statements reading its column."""
    change = changes.Change(
        kind=changes.Kind.BROKEN,
        source="warehouse",
        asset="acme.sales.orders",
        concept="sales/orders",
        claims=(values.Claim(kind="unique", column="Total"),),
    )
    found = impact.dependents(change, [ORDERS, CUSTOMERS], GOLD)
    assert found.columns == ("acme.sales.orders.Total",)
    assert found.questions == ("paid", "broken", "ghost")


def test_sources() -> None:
    """Only the changed source's tables are traced against.

    The customers table belongs to another source here, so a
    statement joining it cannot be traced and is matched by name.
    """
    elsewhere = dataclasses.replace(
        CUSTOMERS,
        binding=values.Binding(
            source="lake", kind="table", name="acme.sales.customers"
        ),
    )
    change = altered(*(c for c in COLUMNS if c.name != "status"))
    found = impact.dependents(change, [ORDERS, elsewhere], GOLD)
    assert found.questions == ("paid", "names", "broken", "ghost")


def test_traced() -> None:
    """Metric SQL is read by its lineage too."""
    paid = values.Concept(
        path="metrics/paid",
        kind="Attested Computation",
        extensions={"computation": GOLD[0][1]},
    )
    count = values.Concept(
        path="metrics/count",
        kind="Attested Computation",
        extensions={"computation": GOLD[1][1]},
    )
    change = altered(*(c for c in COLUMNS if c.name != "status"))
    found = impact.dependents(change, [ORDERS, CUSTOMERS, paid, count])
    assert found.concepts == ("metrics/paid",)


def test_star() -> None:
    """A star reads every column, so a dropped one reaches it."""
    change = altered(*(c for c in COLUMNS if c.name != "status"))
    starred = (
        ("all", "SELECT * FROM acme.sales.orders"),
        ("some", "SELECT o.* FROM sales.orders o"),
        ("rows", "SELECT COUNT(*) FROM acme.sales.orders"),
    )
    found = impact.dependents(change, [ORDERS], starred)
    assert found.questions == ("all", "some")


SPEND = definition.derive(
    values.Concept(
        path="metrics/spend",
        kind="Attested Computation",
        extensions={"computation": "spend.sql"},
    ),
    "SELECT c.name, SUM(o.total) FROM acme.sales.orders o"
    " JOIN acme.sales.customers c ON o.customer = c.id GROUP BY c.name",
    {
        "acme.sales.orders": [column.name for column in COLUMNS],
        "acme.sales.customers": ["id", "name"],
    },
    "warehouse",
)


def test_recorded() -> None:
    """A definition's recorded lineage finds it by column."""
    dropped = altered(*(c for c in COLUMNS if c.name != "customer"))
    kept = altered(*(c for c in COLUMNS if c.name != "status"))
    concepts = [ORDERS, SPEND]
    assert impact.dependents(dropped, concepts).concepts == ("metrics/spend",)
    assert not impact.dependents(kept, concepts).concepts
    whole = impact.dependents(CHANGE, concepts)
    assert whole.concepts == ("metrics/spend",)


def test_untraceable() -> None:
    """SQL naming a table no concept describes uses the record."""
    inline = dataclasses.replace(
        SPEND,
        extensions={
            **SPEND.extensions,
            "computation": "SELECT o.customer, r.amount FROM"
            " acme.sales.orders o JOIN acme.sales.refunds r"
            " ON r.id = o.id",
        },
    )
    dropped = altered(*(c for c in COLUMNS if c.name != "customer"))
    kept = altered(*(c for c in COLUMNS if c.name != "status"))
    assert impact.dependents(dropped, [ORDERS, inline]).concepts == (
        "metrics/spend",
    )
    assert not impact.dependents(kept, [ORDERS, inline]).concepts


def test_origin() -> None:
    """A lineage traced against another source does not apply."""
    traced = definition.recorded(SPEND)
    assert traced is not None
    elsewhere = dataclasses.replace(
        SPEND,
        extensions={
            **SPEND.extensions,
            definition.KEY: definition.render(traced, "lake"),
        },
    )
    unnamed = dataclasses.replace(
        SPEND,
        path="metrics/unnamed",
        extensions={
            **SPEND.extensions,
            definition.KEY: definition.render(traced, ""),
        },
    )
    dropped = altered(*(c for c in COLUMNS if c.name != "customer"))
    found = impact.dependents(dropped, [ORDERS, elsewhere, unnamed])
    assert found.concepts == ("metrics/unnamed",)


def test_dialect() -> None:
    """A definition's runtime names the dialect its SQL is read in."""
    quoted = 'SELECT "status" FROM acme.sales.orders'
    local = values.Concept(
        path="metrics/local",
        kind="Attested Computation",
        extensions={"runtime": "sqlite", "computation": quoted},
    )
    plain = dataclasses.replace(
        local, path="metrics/plain", extensions={"computation": quoted}
    )
    dropped = altered(*(c for c in COLUMNS if c.name != "status"))
    found = impact.dependents(dropped, [ORDERS, local, plain])
    assert found.concepts == ("metrics/local",)
