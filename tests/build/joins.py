# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: declared and inferred joins, and the rules that gate them."""

from groundwork.build import joins
from groundwork.core import values
from tests.build import fakes

CUSTOMERS = "acme.sales.customers"
ORDERS = "acme.sales.orders"


def asset(
    name: str, *columns: values.Column, restricted: bool = False
) -> values.Asset:
    """Builds a table.

    Args:
        name: The fully qualified name.
        *columns: Its columns.
        restricted: Whether row-level security applies.

    Returns:
        The asset.
    """
    return values.Asset(
        "warehouse", name, "table", tuple(columns), restricted=restricted
    )


def reasons(outcome: joins.Outcome) -> dict[str, str]:
    """Maps each rejected child column to its reason.

    Args:
        outcome: The joiner's outcome.

    Returns:
        The reasons, by child column.
    """
    return {entry.column: entry.reason for entry in outcome.rejected}


def test_declared() -> None:
    """Declared references are taken as stated, without profiling."""
    source = fakes.Warehouse(fakes.sales())
    customers, orders = fakes.sales()
    outcome = joins.Joiner(source).join(orders, [customers, orders])
    assert outcome.accepted == (
        joins.Join("customer_id", CUSTOMERS, "id", "declared"),
    )
    assert not outcome.rejected
    assert not source.calls


def test_inferred() -> None:
    """A named, contained and unique candidate becomes a draft join."""
    customers = asset(CUSTOMERS, fakes.column("id", key=True))
    orders = asset(ORDERS, fakes.column("id"), fakes.column("customer_id"))
    source = fakes.Warehouse([customers, orders])
    outcome = joins.Joiner(source).join(orders, [customers, orders])
    assert outcome.accepted == (
        joins.Join("customer_id", CUSTOMERS, "id", "inferred"),
    )
    assert source.calls == [
        (
            ORDERS,
            (values.Claim("containment", "customer_id", (CUSTOMERS, "id")),),
        ),
        (CUSTOMERS, (values.Claim("unique", "id"),)),
    ]
    assert joins.extension(outcome.accepted) == [
        {
            "column": "customer_id",
            "target": CUSTOMERS,
            "field": "id",
            "origin": "inferred",
            "status": "draft",
        }
    ]


def test_integer() -> None:
    """A shared integer name not naming the parent is trivial."""
    regions = asset("acme.geo.regions", fakes.column("region_code", key=True))
    stores = asset("acme.geo.stores", fakes.column("region_code"))
    zones = asset("acme.geo.zones", fakes.column("id", key=True))
    places = asset("acme.geo.places", fakes.column("id"))
    source = fakes.Warehouse([regions, stores, zones, places])
    outcome = joins.Joiner(source).join(stores, source.assets)
    assert not outcome.accepted
    assert "integer overlap" in reasons(outcome)["region_code"]
    assert not source.calls
    bare = joins.Joiner(source).join(places, source.assets)
    assert bare == joins.Outcome()


def test_strings() -> None:
    """A shared key-like string name may join when the data agrees."""
    products = asset(
        "acme.sales.products", fakes.column("sku", "STRING", key=True)
    )
    lines = asset("acme.sales.lines", fakes.column("sku", "STRING"))
    source = fakes.Warehouse([products, lines])
    outcome = joins.Joiner(source).join(lines, [products, lines])
    assert outcome.accepted == (
        joins.Join("sku", "acme.sales.products", "sku", "inferred"),
    )


def test_rejected() -> None:
    """Every rule that fails gives its own reason."""
    customers = asset(CUSTOMERS, fakes.column("id", key=True))
    orders = asset(ORDERS, fakes.column("customer_id"))
    contained = values.Claim("containment", "customer_id", (CUSTOMERS, "id"))
    source = fakes.Warehouse([customers, orders])
    source.broken[ORDERS] = {contained}
    outcome = joins.Joiner(source).join(orders, source.assets)
    assert "95%" in reasons(outcome)["customer_id"]
    source.broken = {CUSTOMERS: {values.Claim("unique", "id")}}
    outcome = joins.Joiner(source).join(orders, source.assets)
    assert "not unique" in reasons(outcome)["customer_id"]
    source.broken = {}
    source.rows[ORDERS] = 0
    outcome = joins.Joiner(source).join(orders, source.assets)
    assert "empty" in reasons(outcome)["customer_id"]
    source.rows = {}
    source.failing = {ORDERS}
    outcome = joins.Joiner(source).join(orders, source.assets)
    assert reasons(outcome)["customer_id"].startswith("unconfirmed")
    assert outcome.rejected[0].asset == ORDERS
    assert not outcome.accepted


def test_screened() -> None:
    """Types, sensitivity and restriction are judged without data."""
    customers = asset(CUSTOMERS, fakes.column("id", key=True))
    typed = asset(ORDERS, fakes.column("customer_id", "STRING"))
    secret = asset(ORDERS, fakes.column("customer_id", sensitive=True))
    hidden = asset(ORDERS, fakes.column("customer_id"), restricted=True)
    expected = {
        typed: "not compatible",
        secret: "sensitive",
        hidden: "restricted",
    }
    for child, reason in expected.items():
        source = fakes.Warehouse([customers, child])
        outcome = joins.Joiner(source).join(child, source.assets)
        assert reason in reasons(outcome)["customer_id"]
        assert not source.calls


def test_nested() -> None:
    """Nested fields are never join candidates."""
    customers = asset(CUSTOMERS, fakes.column("id", key=True))
    orders = asset(ORDERS, fakes.column("ship.customer_id"))
    source = fakes.Warehouse([customers, orders])
    assert joins.Joiner(source).join(orders, source.assets) == (
        joins.Outcome()
    )


def test_names() -> None:
    """Types fold into families and table names into id stems."""
    assert joins.family("NUMERIC(10, 2)") == "decimal"
    assert joins.family("FLOAT64") == "float"
    assert joins.family("STRUCT<a INT64>") == "STRUCT"
    assert joins.stems("acme.sales.categories") == (
        "categoriesid",
        "categoryid",
    )
    assert joins.stems("acme.sales.staff") == ("staffid",)
    assert joins.norm("Customer-ID") == "customerid"


def test_section() -> None:
    """Joins become body links where the parent has a concept."""
    accepted = [
        joins.Join("customer_id", CUSTOMERS, "id", "declared"),
        joins.Join("store", "other.stores", "id", "inferred"),
    ]
    paths = {CUSTOMERS: "bigquery/acme/sales/customers"}
    text = joins.section(accepted, paths)
    assert text.startswith("# Joins\n\n")
    assert (
        f"- `customer_id` -> [{CUSTOMERS}](/bigquery/acme/sales/customers.md)"
        " `id` (declared)"
    ) in text
    assert "- `store` -> other.stores `id` (inferred, draft)" in text
    assert joins.section([], paths) == ""
    assert "status" not in joins.extension(accepted)[0]


def test_indexed() -> None:
    """Looking columns up by name finds what every pair would, in order.

    The candidates over a wide mix of names, keys and nested fields
    equal those a check of every column pair against matches finds.
    """
    names = (
        "id",
        "customer_id",
        "customerid",
        "customer",
        "order_key",
        "Order-Key",
        "code",
        "region_code",
        "info.id",
        "orders_id",
        "note",
    )
    tables = [
        asset(
            name,
            *(
                values.Column(column, "STRING", key=place % 4 == 0)
                for place, column in enumerate(names[offset:] + names[:offset])
            ),
        )
        for offset, name in enumerate(
            ("acme.sales.customers", "acme.sales.orders", "acme.sales.regions")
        )
    ]
    for child in tables:
        pairs = [
            joins.Join(column.name, parent.name, other.name, "inferred")
            for column in child.columns
            if not joins.nested(column)
            for parent in tables
            if parent.name != child.name
            for other in parent.columns
            if not joins.nested(other) and joins.matches(column, parent, other)
        ]
        assert pairs and joins.candidates(child, tables) == pairs
