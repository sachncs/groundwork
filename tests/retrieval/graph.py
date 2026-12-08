# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: following links, and the shortest join path between tables."""

from groundwork.bundle import definition
from groundwork.core import values
from groundwork.retrieval import graph


def table(name: str, *joins: tuple[str, str, str]) -> values.Concept:
    """Builds a table's concept with its joins.

    Args:
        name: The table's name.
        *joins: Each join's own column, target and target column.

    Returns:
        The concept.
    """
    return values.Concept(
        path=f"shop/{name}",
        kind="SQLite Table",
        title=name,
        binding=values.Binding("shop", "table", name),
        extensions={
            graph.JOINS: [
                {"column": column, "target": target, "field": field}
                for column, target, field in joins
            ]
        },
    )


def term(path: str, tables: list[str], joined: list[str]) -> values.Concept:
    """Builds a definition with a recorded lineage.

    Args:
        path: The concept ID.
        tables: The tables its lineage reads.
        joined: The columns it joins on.

    Returns:
        The concept.
    """
    return values.Concept(
        path=path,
        kind="Attested Computation",
        extensions={
            definition.KEY: {
                "source": "shop",
                "tables": tables,
                "columns": joined,
                "joined": joined,
            },
            graph.ALTERNATIVES: ["terms/other", "terms/missing"],
        },
    )


def concepts() -> list[values.Concept]:
    """Builds a small bundle: four tables, one joined only by history.

    Returns:
        The concepts.
    """
    return [
        table("orders", ("customer", "acme.customers", "id")),
        table("customers", ("region", "regions", "id")),
        table("regions"),
        table("islands"),
        table("refunds"),
        term(
            "terms/refunds",
            ["orders", "refunds"],
            ["orders.id", "refunds.order"],
        ),
        term("terms/other", ["orders"], ["orders.id"]),
        values.Concept(
            path="shop/broken",
            kind="SQLite Table",
            binding=values.Binding("shop", "table", "broken"),
            extensions={graph.JOINS: ["nonsense", {"column": "x"}]},
        ),
    ]


def test_expand() -> None:
    """A definition reaches its tables, then its alternatives."""
    found = graph.Graph(concepts())
    assert found.expand("terms/refunds") == [
        "shop/orders",
        "shop/refunds",
        "terms/other",
    ]
    assert found.expand("shop/customers") == ["shop/orders", "shop/regions"]
    assert found.expand("shop/islands") == []
    assert found.expand("nowhere") == []
    assert not graph.joins(values.Concept(path="x", kind="Reference"))


def test_route() -> None:
    """Declared and mined joins connect tables by the fewest steps."""
    found = graph.Graph(concepts())
    route = found.route(["refunds", "regions", "islands", "regions"])
    assert route.tables == ("refunds", "orders", "customers", "regions")
    assert route.keys == (
        ("refunds.order", "orders.id"),
        ("orders.customer", "customers.id"),
        ("customers.region", "regions.id"),
    )
    assert route.missing == ("islands",)
    assert found.route([]) == graph.Route()
    assert found.route(["orders"]).tables == ("orders",)


def test_within() -> None:
    """A path passes only through the tables it is allowed."""
    found = graph.Graph(concepts())
    around = found.route(["orders", "regions"], {"orders", "regions"})
    assert around.tables == ("orders",)
    assert around.missing == ("regions",)
    through = found.route(
        ["orders", "regions"], {"orders", "customers", "regions"}
    )
    assert through.tables == ("orders", "customers", "regions")


def test_paired() -> None:
    """Only one column on each of two tables makes a key pair."""
    assert graph.paired(["b.x", "a.y"]) == ("a.y", "b.x")
    assert graph.paired(["a.x", "a.y"]) is None
    assert graph.paired(["a.x", "b.y", "c.z"]) is None
    found = graph.Graph([])
    found.link("a.x", "a.y")
    assert not found.edges


def test_unknown() -> None:
    """A join to a table no concept binds is never a step of a path."""
    found = graph.Graph(
        [
            table("orders", ("customer", "customers", "id")),
            table("refunds", ("order", "orders", "id")),
            table("customers", ("store", "stores", "id")),
        ]
    )
    assert "stores" not in found.edges
    assert "stores" not in found.edges["customers"]
    route = found.route(["refunds", "stores", "customers"])
    assert route.tables == ("refunds", "orders", "customers")
    assert route.missing == ("stores",)


def test_leaders() -> None:
    """Only the first of each set of alternatives is kept."""

    def drafted(path: str, *others: str) -> values.Concept:
        """Drafts a definition that lists its alternatives.

        Args:
            path: Its ID.
            *others: The IDs of its alternatives.

        Returns:
            The concept.
        """
        return values.Concept(
            path=path,
            kind="Attested Computation",
            extensions={graph.ALTERNATIVES: list(others)},
        )

    first = drafted("terms/female", "terms/female-2", "terms/female-3")
    second = drafted("terms/female-2", "terms/female", "terms/female-3")
    other = drafted("terms/male")
    plain = table("orders")
    kept = graph.leaders([first, plain, second, other])
    assert [concept.path for concept in kept] == [
        "terms/female",
        "shop/orders",
        "terms/male",
    ]
    assert graph.leaders([second, first]) == [second]
