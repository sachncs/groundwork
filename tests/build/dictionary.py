# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: definitions proposed from a data dictionary, with no history."""

import dataclasses
import pathlib
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence

import pytest

from groundwork.build import dictionary
from groundwork.build import discovery
from groundwork.build import joins
from groundwork.build import units
from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import sqlite

SCHEMA = """
CREATE TABLE regions (id INTEGER PRIMARY KEY, label TEXT);
CREATE TABLE customers (
    id INTEGER PRIMARY KEY, name TEXT, status INTEGER,
    is_member INTEGER, region INTEGER REFERENCES regions (id),
    vip TEXT, has_card TEXT, flagged INTEGER
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY, customer INTEGER REFERENCES customers (id),
    amount REAL, state TEXT
);
CREATE TABLE lines (
    "order" INTEGER, line INTEGER, sku TEXT, PRIMARY KEY ("order", line)
);
CREATE TABLE notes (
    "order" INTEGER, line INTEGER, text TEXT,
    FOREIGN KEY ("order", line) REFERENCES lines
);
INSERT INTO regions VALUES (1, 'North'), (2, 'South');
INSERT INTO customers VALUES
    (1, 'Ana', 1, 1, 1, 'Y', 'yes', 1),
    (2, 'Ben', 0, 0, 2, 'N', 'maybe', 0),
    (3, 'Cy', 2, 0, 1, 'N', 'no', 0);
INSERT INTO orders VALUES (1, 1, 10, 'D'), (2, 2, 20, 'O');
"""
DESCRIPTIONS = {
    "customers": (
        "column,description,values\n"
        'status,Account status.,"1 = active, 0 = inactive"\n'
        'vip,Very important.,"Y: yes; N: no"\n'
        'name,"Note: the full name, as given",\n'
    ),
    "orders": (
        "column,description,values\n"
        "state,Where it stands.,\"'D' means delivered, 'O' means open\"\n"
    ),
}


@pytest.fixture(name="shop")
def fixture() -> Iterator[sqlite.Sqlite]:
    """Builds a small shop database with its data dictionary.

    Yields:
        The source bound to it.
    """
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        connection = sqlite3.connect(root / "shop.sqlite")
        connection.executescript(SCHEMA)
        connection.commit()
        connection.close()
        (root / "descriptions").mkdir()
        for table, text in DESCRIPTIONS.items():
            file = root / "descriptions" / f"{table}.csv"
            file.write_text(text, encoding="utf-8")
        yield sqlite.Sqlite("shop", str(root / "shop.sqlite"))


def keyed(
    source: sqlite.Sqlite, assets: Sequence[values.Asset]
) -> list[tuple[str, joins.Join]]:
    """Finds the joins the build would accept.

    Args:
        source: The source.
        assets: Its assets.

    Returns:
        Each accepted join, with its child asset.
    """
    return [
        (asset.name, join)
        for asset in assets
        for join in joins.Joiner(source).join(asset, assets).accepted
    ]


def proposed(
    source: sqlite.Sqlite, assets: Sequence[values.Asset] | None = None
) -> dict[str, discovery.Finding]:
    """Proposes definitions for the shop.

    Args:
        source: The source.
        assets: The assets to propose from; its survey by default.

    Returns:
        Each finding, by its unit's defining text.
    """
    chosen = list(source.survey()) if assets is None else list(assets)
    found = dictionary.propose(source, chosen, keyed(source, chosen), "sqlite")
    return {finding.unit.text: finding for finding in found}


def test_codes() -> None:
    """Documented codes are read in their usual spellings."""
    assert dictionary.codes("1 = active, 0 = inactive") == (
        ("1", "active"),
        ("0", "inactive"),
    )
    assert dictionary.codes("Values: 'A' means approved; 'R' means held") == (
        ("A", "approved"),
        ("R", "held"),
    )
    assert dictionary.codes("Kind. Values: M: male\nF: female") == (
        ("M", "male"),
        ("F", "female"),
    )
    assert not dictionary.codes("Note: the full name")
    assert not dictionary.codes("1 = the first of many long words here")
    assert not dictionary.codes("Values: done or open")


def test_names() -> None:
    """Flag names lose their marks; table names become words."""
    assert dictionary.subject("HasChildren") == "children"
    assert dictionary.subject("member_flag") == "member"
    assert dictionary.noun("acme.sales.order_lines") == "order lines"
    assert dictionary.flaglike(values.Column("is_member", "INTEGER"))
    assert not dictionary.flaglike(values.Column("issue", "INTEGER"))
    assert not dictionary.flaglike(values.Column("is", "INTEGER"))


def test_coded(shop: sqlite.Sqlite) -> None:
    """Each documented code is a subset named by its label.

    Args:
        shop: The shop database.
    """
    found = proposed(shop)
    active = found["customers.status = 1"]
    assert active.phrases[0] == "active customers"
    assert active.terms == ("active customers",)
    assert active.origin == "dictionary"
    assert active.uses == 0
    assert "values the dictionary does not list" in active.note
    assert found["customers.status = 0"].phrases[0] == "inactive customers"
    delivered = found["orders.state = 'D'"]
    assert delivered.phrases[0] == "delivered orders"
    assert delivered.note == dictionary.NOTES["confirmed"]
    assert delivered.unit.sql == (
        "SELECT * FROM orders WHERE orders.state = 'D'"
    )


def test_answers(shop: sqlite.Sqlite) -> None:
    """Yes and no codes are named by what the column marks.

    Args:
        shop: The shop database.
    """
    found = proposed(shop)
    assert found["customers.vip = 'Y'"].phrases[0] == "vip customers"
    assert found["customers.vip = 'N'"].phrases[0] == "not vip customers"
    assert not any("name" in text for text in found)


def test_flags(shop: sqlite.Sqlite) -> None:
    """A flag the data proves is proposed; an unproven one is not.

    Args:
        shop: The shop database.
    """
    found = proposed(shop)
    member = found["customers.is_member = 1"]
    assert member.phrases[0] == "member customers"
    assert "0 and 1" in member.note
    assert not any("has_card" in text for text in found)
    assert not any("flagged" in text for text in found)


def test_paths(shop: sqlite.Sqlite) -> None:
    """Declared keys define paths of one and two steps.

    Args:
        shop: The shop database.
    """
    found = proposed(shop)
    assert found["customers.id = orders.customer"].phrases[0] == (
        "customers and orders"
    )
    both = found[
        "customers.id = orders.customer AND customers.region = regions.id"
    ]
    assert both.unit.tables == ("customers", "orders", "regions")
    assert both.note == "Joined by keys the source declares."
    composite = found[
        'lines.line = notes.line AND lines."order" = notes."order"'
    ]
    assert composite.unit.kind == "path"


def test_proven() -> None:
    """A path over a key the data proved says so."""
    customers = values.Asset(
        "shop",
        "customers",
        "table",
        (values.Column("id", "INTEGER", key=True),),
    )
    orders = values.Asset(
        "shop", "orders", "table", (values.Column("customer_id", "INTEGER"),)
    )
    found = dictionary.paths(
        [("orders", joins.Join("customer_id", "customers", "id", "inferred"))],
        [customers, orders],
        {"customers": ["id"], "orders": ["customer_id"]},
        "sqlite",
    )
    assert [finding.note for finding in found] == [
        "Joined by keys the data proved."
    ]


def test_kept(shop: sqlite.Sqlite) -> None:
    """Sensitive columns and restricted assets are never proposed.

    Args:
        shop: The shop database.
    """
    assets = []
    for asset in shop.survey():
        if asset.name == "orders":
            asset = dataclasses.replace(asset, restricted=True)
        columns = tuple(
            (
                dataclasses.replace(column, sensitive=True)
                if column.name == "vip"
                else column
            )
            for column in asset.columns
        )
        assets.append(dataclasses.replace(asset, columns=columns))
    found = proposed(shop, assets)
    assert not any("vip" in text or "orders." in text for text in found)
    assert "customers.status = 1" in found


class Blind(sqlite.Sqlite):
    """A source whose profile always fails."""

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Fails to profile.

        Args:
            asset: The table.
            claims: The claims.

        Raises:
            errors.Drift: Always.
        """
        raise errors.Drift(f"cannot profile {asset.name}")


def test_unchecked(shop: sqlite.Sqlite) -> None:
    """Codes are proposed when the profile fails; flags are not.

    Args:
        shop: The shop database.
    """
    blind = Blind("shop", str(shop.path))
    found = proposed(blind)
    assert found["customers.status = 1"].note == dictionary.NOTES["unchecked"]
    assert "customers.is_member = 1" not in found


def test_untraced(
    shop: sqlite.Sqlite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is proposed from SQL that does not trace.

    Args:
        shop: The source.
        monkeypatch: Replaces the extraction with one that fails.
    """
    assets = list(shop.survey())
    joined = keyed(shop, assets)

    def refuse(*arguments: object) -> tuple[units.Unit, ...]:
        """Refuses every statement.

        Args:
            *arguments: Ignored.

        Raises:
            errors.Invalid: Always.
        """
        raise errors.Invalid(f"refused {len(arguments)}")

    monkeypatch.setattr(units, "extract", refuse)
    assert not dictionary.propose(shop, assets, joined, "sqlite")


def test_literals() -> None:
    """Codes are written as the literal the column's type takes."""
    flag = values.Column("is_on", "BOOLEAN")
    text = values.Column("code", "TEXT")
    assert dictionary.literal(flag, "true").sql() == "TRUE"
    assert dictionary.literal(flag, "1").sql() == "1"
    assert dictionary.literal(text, "1").sql() == "'1'"
    assert dictionary.kind(values.Column("n", "INTEGER")) == "integer"
