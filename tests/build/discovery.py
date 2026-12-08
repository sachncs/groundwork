# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: findings drafted as definition concepts."""

import datetime
from collections.abc import Mapping, Sequence

from groundwork.build import discovery
from groundwork.build import units
from groundwork.bundle import definition
from groundwork.core import values
from groundwork.retrieval import search

SCHEMA: Mapping[str, Sequence[str]] = {
    "customers": ("id", "name", "status", "region"),
    "orders": ("id", "customer", "amount", "status"),
}
EVENT = values.Event(
    "groundwork/discovery",
    datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc),
)


def unit(sql: str, position: int = 0) -> units.Unit:
    """Lifts one unit out of a statement over SCHEMA.

    Args:
        sql: The statement.
        position: Which of its units to take.

    Returns:
        The unit.
    """
    return units.extract(sql, SCHEMA, "sqlite")[position]


ACTIVE = unit("SELECT id FROM customers WHERE status = 1")
NORTH = unit("SELECT id FROM customers WHERE region = 3")
PATH = unit("SELECT o.id FROM orders o JOIN customers c ON o.customer = c.id")


def draft(*findings: discovery.Finding) -> dict[str, values.Concept]:
    """Drafts findings over SCHEMA.

    Args:
        *findings: The findings.

    Returns:
        The concepts, by concept ID.
    """
    concepts = discovery.draft(findings, "shop", "sqlite", SCHEMA, EVENT)
    return {concept.path: concept for concept in concepts}


def test_concept() -> None:
    """A finding becomes a draft definition that records its lineage."""
    finding = discovery.Finding(
        ACTIVE,
        ("active customers", "active", "status"),
        terms=("active customers",),
        uses=3,
        questions=("How many active customers?", "Name them."),
        support=2,
    )
    (concept,) = draft(finding).values()
    assert concept.path == "definitions/shop/active-customers"
    assert concept.kind == "Attested Computation"
    assert concept.title == "Active customers"
    assert concept.tags == ("active", "status")
    assert concept.status is values.Status.DRAFT
    assert concept.generated == EVENT
    assert concept.description == (
        "The customers rows where customers.status = 1."
    )
    assert concept.extensions["runtime"] == "sqlite"
    assert concept.extensions["computation"] == (
        "SELECT * FROM customers WHERE customers.status = 1"
    )
    assert concept.extensions[discovery.EXTENSION] == {
        "kind": "subset",
        "origin": "history",
        "uses": 3,
        "support": 2,
        "phrase": "active customers",
        "terms": ["active customers"],
    }
    assert discovery.ALTERNATIVES not in concept.extensions
    recorded = definition.recorded(concept)
    assert recorded is not None and recorded.filtered == ("customers.status",)
    assert definition.origin(concept) == "shop"
    assert (
        "Used by 3 past queries in query history, 2 of them distinct."
        in concept.body
    )
    assert "- How many active customers?" in concept.body
    assert "```sql\nSELECT * FROM customers" in concept.body


def test_alternatives() -> None:
    """Two units one term names are both drafted, linked both ways."""
    concepts = draft(
        discovery.Finding(
            ACTIVE, ("active",), terms=("active customers",), uses=3
        ),
        discovery.Finding(
            NORTH,
            ("active customers",),
            terms=("active customers",),
            uses=1,
        ),
    )
    first = concepts["definitions/shop/active"]
    second = concepts["definitions/shop/active-customers"]
    assert first.extensions[discovery.ALTERNATIVES] == [second.path]
    assert second.extensions[discovery.ALTERNATIVES] == [first.path]
    assert first.links == (second.path,)
    assert second.links == (first.path,)
    assert '"active customers"' in first.body
    engine = search.Search(list(concepts.values()))
    found = [hit.path for hit in engine.find("active customers")]
    assert set(found) == {first.path, second.path}


def test_numbered() -> None:
    """Findings that share a title phrase get numbered IDs."""
    concepts = draft(
        discovery.Finding(ACTIVE, ("big",), uses=2),
        discovery.Finding(NORTH, ("big",), uses=1),
    )
    assert sorted(concepts) == [
        "definitions/shop/big",
        "definitions/shop/big-2",
    ]
    assert concepts["definitions/shop/big-2"].extensions[
        discovery.ALTERNATIVES
    ] == ["definitions/shop/big"]


def test_repeats() -> None:
    """A unit found twice is drafted once, from its most used one."""
    concepts = draft(
        discovery.Finding(ACTIVE, ("rare",), uses=1),
        discovery.Finding(
            ACTIVE, ("active",), origin="dictionary", note="Checked."
        ),
        discovery.Finding(ACTIVE, ("common",), uses=4),
    )
    assert list(concepts) == ["definitions/shop/common"]


def test_dictionary() -> None:
    """A finding from the dictionary says so, with its note."""
    (concept,) = draft(
        discovery.Finding(
            ACTIVE,
            ("active customers",),
            origin="dictionary",
            note="The profile found exactly these codes.",
        )
    ).values()
    assert "Proposed from the data dictionary" in concept.body
    assert "The profile found exactly these codes." in concept.body
    record = concept.extensions[discovery.EXTENSION]
    assert isinstance(record, Mapping)
    assert record["note"] == "The profile found exactly these codes."
    assert record["uses"] == 0


def test_labels() -> None:
    """A finding without phrases is named by its structure."""
    concepts = draft(
        discovery.Finding(PATH, uses=1),
        discovery.Finding(ACTIVE, uses=1),
    )
    assert concepts["definitions/shop/customers-and-orders"].title == (
        "Customers and orders"
    )
    assert concepts["definitions/shop/status-subset"].description.startswith(
        "The customers rows"
    )


def test_untraced() -> None:
    """A unit whose SQL does not trace against the catalog is left."""
    stray = units.Unit(
        "subset",
        "SELECT * FROM gone WHERE gone.x = 1",
        "gone.x = 1",
        ("gone",),
        ("gone.x",),
    )
    assert not draft(discovery.Finding(stray, ("gone",), uses=5))


def test_slug() -> None:
    """Concept IDs keep letters and digits, and are never empty."""
    assert discovery.slug("Rate of return (%)") == "rate-of-return"
    assert discovery.slug("!!") == "definition"
    assert len(discovery.slug("word " * 40)) <= 60


def test_annotate() -> None:
    """A table's concept lists the units past queries took over it."""
    table = values.Concept(
        path="sqlite/customers",
        kind="Table",
        title="Customers",
        body="# Customers\n",
        binding=values.Binding(source="shop", kind="table", name="customers"),
        tags=("people",),
    )
    noted = discovery.annotate(
        table,
        [
            discovery.Finding(NORTH, ("north",), uses=1, support=1),
            discovery.Finding(ACTIVE, ("active",), uses=3, support=2),
            discovery.Finding(PATH, ("customers and orders",), uses=4),
            discovery.Finding(
                unit("SELECT id FROM orders WHERE status = 'done'"),
                ("done",),
                uses=5,
                support=5,
            ),
            discovery.Finding(
                unit("SELECT id FROM customers WHERE name = 'x'"),
                ("name subset",),
                uses=1,
                support=1,
            ),
        ],
    )
    assert noted.body == (
        "# Customers\n\n# Past uses\n\n"
        "- `customers.status = 1`: active (2)\n"
        "- `customers.name = 'x'` (1)\n"
        "- `customers.region = 3`: north (1)\n"
    )
    assert noted.tags == ("people", "active", "north")
    assert discovery.annotate(table, [discovery.Finding(PATH)]) is table
    unbound = values.Concept(path="glossary/x", kind="Reference")
    assert discovery.annotate(unbound, [discovery.Finding(ACTIVE)]) is (
        unbound
    )


def test_ranked() -> None:
    """Alternatives come best supported first; held ones are kept."""
    term = ("active customers",)
    lapsed = unit("SELECT id FROM customers WHERE status = 2")
    concepts = discovery.draft(
        [
            discovery.Finding(ACTIVE, term, term, uses=3, support=3),
            discovery.Finding(NORTH, ("north",), term, uses=5, support=5),
            discovery.Finding(PATH, ("customers and orders",), uses=1),
        ],
        "shop",
        "sqlite",
        SCHEMA,
        EVENT,
        held=[
            discovery.Finding(lapsed, ("lapsed",), term, uses=1, support=1),
            discovery.Finding(ACTIVE, ("again",), term, uses=1, support=1),
        ],
    )
    north, active, path = concepts[0], concepts[1], concepts[2]
    assert (north.title, active.title) == ("North", "Active customers")
    assert north.extensions[discovery.ALTERNATIVES] == [active.path]
    assert discovery.ALTERNATIVES not in path.extensions
    listed = active.body.split("# Alternatives", 1)[1]
    assert listed.index("[North]") < listed.index("- Lapsed")
    assert (
        "Used by 1 distinct past query, not a definition of its own." in listed
    )
    assert "Used by 5 distinct past queries." in listed
    assert "Again" not in active.body
    assert active.links == (north.path,)


def test_memo() -> None:
    """A memo of traced SQL drafts what tracing afresh drafts."""
    broken = units.Unit(
        "subset",
        "SELECT nope FROM customers",
        "nope",
        ("customers",),
        ("customers.nope",),
    )
    findings = [
        discovery.Finding(ACTIVE, ("active customers",)),
        discovery.Finding(PATH, ("orders of customers",)),
        discovery.Finding(broken, ("nothing",)),
    ]
    memo: dict[str, Mapping[str, object] | None] = {}
    first = discovery.trace(findings, "shop", "sqlite", SCHEMA, memo)
    assert set(memo) == {ACTIVE.sql, PATH.sql, broken.sql}
    assert memo[broken.sql] is None
    again = discovery.trace(findings, "shop", "sqlite", {}, memo)
    assert (
        again == first == discovery.trace(findings, "shop", "sqlite", SCHEMA)
    )
    assert discovery.write(first, "shop", "sqlite", EVENT) == (
        discovery.draft(findings, "shop", "sqlite", SCHEMA, EVENT)
    )
