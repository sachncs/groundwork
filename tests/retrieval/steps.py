# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: retrieval's steps, called one at a time by an outside agent."""

import pathlib
import tempfile

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.retrieval import checker
from groundwork.retrieval import harness
from groundwork.retrieval import notes
from groundwork.retrieval import steps
from tests.retrieval import checker as checked
from tests.retrieval import harness as looped


def made() -> steps.Steps:
    """Readies the steps over the small shop bundle.

    Returns:
        The steps, their lookup holding the customers' cities.
    """
    return steps.Steps(looped.made())


def hidden(concept: values.Concept) -> bool:
    """Hides the customers table from a caller.

    Args:
        concept: Any concept.

    Returns:
        False for the customers table's concept only.
    """
    return concept.path != "shop/customers"


def test_bound() -> None:
    """An excerpt states its tokens and never runs past its limit."""
    found = steps.bound("search", ["one two", "three four five"], 12)
    assert found.text.splitlines()[-1] == f"[search: {found.tokens} tokens]"
    assert found.tokens == notes.size(found.text) <= 12
    assert "1 more lines left out" in found.text
    long = steps.bound("concept", [" ".join(["word"] * 50)], 20)
    assert long.tokens <= 20 and "..." in long.text
    empty = steps.bound("values", [])
    assert empty.text == "nothing found\n[values: 5 tokens]"


def test_search() -> None:
    """Search lists concepts, then columns; a hidden table is gone."""
    found = made().search(looped.QUESTION).text
    assert found.splitlines()[0].startswith("- terms/spend (")
    assert "- column customers.name: The customer's full name." in found
    assert "- column customers.id\n" in found
    seen = made().search(looped.QUESTION, hidden).text
    assert "shop/customers" not in seen and "customers." not in seen
    assert made().search(looped.QUESTION, count=1).text.count("\n- ") == 1


def test_concept() -> None:
    """A concept reads briefly or in full; hidden reads as missing."""
    walk = made()
    brief = walk.concept("shop/customers").text
    assert brief.startswith("## customers\n- `id` (key)")
    assert "note note" not in brief
    assert "note note" in walk.concept("/shop/customers.md", full=True).text
    with pytest.raises(errors.Denial) as missing:
        walk.concept("shop/nowhere")
    with pytest.raises(errors.Denial) as secret:
        walk.concept("shop/customers", hidden)
    assert str(secret.value) == str(missing.value).replace(
        "nowhere", "customers"
    )
    assert walk.concept("Customers").text == brief
    column = walk.concept("column bundle/CUSTOMERS.Name").text
    assert column.startswith("## customers\n- `name`")
    assert len(column) < len(brief)
    for name in ("customers.nowhere", "nowhere.name", "shop/"):
        with pytest.raises(errors.Denial, match="table's name"):
            walk.concept(name)
    with pytest.raises(errors.Denial):
        walk.concept("customers.name", hidden)
    empty = values.Concept(path="terms/empty", kind="Reference")
    bare = steps.Steps(harness.Harness([empty], []))
    assert bare.concept("terms/empty").text.startswith("nothing found")


def test_expand() -> None:
    """Expand follows links to the concepts the caller sees."""
    walk = made()
    assert "- shop/customers (SQLite Table)" in walk.expand("shop/orders").text
    assert walk.expand("shop/orders", hidden).text.startswith("nothing")
    with pytest.raises(errors.Denial, match="not found"):
        walk.expand("shop/customers", hidden)


def test_values() -> None:
    """Values names the columns that hold the question's values."""
    found = made().values(looped.QUESTION).text
    assert "- 'Lisbon' -> customers.city (database)" in found
    assert "- 'retail' -> customers.segment (dictionary)" in found
    assert made().values(looped.QUESTION, hidden).text.startswith("nothing")


def test_joins() -> None:
    """Joins connects tables only through those the caller sees."""
    walk = made()
    found = walk.joins(["Orders", "customers", "audits", "ghosts"]).text
    assert "path: orders -> customers" in found
    assert "- orders.customer = customers.id" in found
    assert "no join reaches: audits" in found
    assert "not found: ghosts" in found
    secret = walk.joins(["orders", "customers"], hidden).text
    assert secret.startswith("not found: customers")


def test_context() -> None:
    """Context fits the harness's notes and their schema together."""
    walk = made()
    found = walk.context(looped.QUESTION, budget=400)
    lines = found.text.splitlines()
    assert lines[-1] == f"[context: {found.tokens} tokens]"
    assert found.tokens == notes.size(found.text) <= 400
    assert "# Total spend" in found.text
    assert (
        "CREATE TABLE orders (id INTEGER, customer INTEGER, amount REAL,"
        " PRIMARY KEY (id), FOREIGN KEY (customer) REFERENCES customers"
        " (id));"
    ) in lines
    assert lines.index("# Total spend") < lines.index(
        "CREATE TABLE audits (entry TEXT);"
    )
    small = walk.context(looped.QUESTION, budget=60)
    assert small.tokens <= 60 and "CREATE TABLE" in small.text
    assert walk.context("zzz qqq").text.startswith("nothing found")


def test_hidden() -> None:
    """A hidden table leaves no note, column or join in the context."""
    walk = made()
    seen = walk.context(looped.QUESTION, hidden, 400).text
    assert "customers" not in seen and "segment" not in seen
    assert "CREATE TABLE orders (" in seen and "FOREIGN KEY" not in seen

    def secret(concept: values.Concept) -> bool:
        """Hides the orders table.

        Args:
            concept: Any concept.

        Returns:
            False for the orders table's concept only.
        """
        return concept.path != "shop/orders"

    alone = walk.context(looped.QUESTION, secret, 400).text
    assert "orders" not in alone and "Total spend" not in alone
    assert "CREATE TABLE customers (" in alone


def test_harnessed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hidden concepts move nothing; each narrowing is built once.

    Args:
        monkeypatch: Keeps fewer narrowings, to see the oldest go.
    """
    walk = made()
    assert walk.harnessed(steps.everyone) is walk.harness
    narrowed = walk.harnessed(hidden)
    assert walk.harnessed(hidden) is narrowed
    assert "shop/customers" not in narrowed.search.concepts
    alone = steps.Steps(narrowed)
    assert walk.search(looped.QUESTION, hidden).text == (
        alone.search(looped.QUESTION).text
    )
    shown = walk.context(looped.QUESTION, hidden, 400).text
    assert narrowed.gather(looped.QUESTION, 400).notes[0].text in shown
    monkeypatch.setattr(steps, "KEPT", 2)
    first = frozenset(walk.narrow)
    for name in ("shop/orders", "shop/audits"):

        def without(concept: values.Concept, name: str = name) -> bool:
            """Hides one concept.

            Args:
                concept: Any concept.
                name: The concept hidden.

            Returns:
                False for that concept only.
            """
            return concept.path != name

        walk.harnessed(without)
    assert len(walk.narrow) == 2 and not first & frozenset(walk.narrow)


def test_relate() -> None:
    """A join is written once, on the side that refers to a key."""
    walk = made()
    keys = {"customers.id", "orders.id"}
    assert walk.relate("orders", keys) == (
        values.Reference("customer", "customers", "id"),
    )
    assert not walk.relate("customers", keys)
    assert walk.assets[1].references == walk.relate("orders", keys)
    joined = [{"column": "entry", "target": "orders", "field": "amount"}]
    loop = harness.Harness(
        (*looped.CONCEPTS[:2], looped.table("audits", joined)),
        looped.ASSETS,
    )
    plain = steps.Steps(loop)
    assert plain.relate("audits", keys) == (
        values.Reference("entry", "orders", "amount"),
    )
    assert plain.relate("orders", keys) == walk.relate("orders", keys)
    assert plain.relate("audits", set()) == plain.relate("audits", keys)


def test_check() -> None:
    """Check says whether a query compiles and names what it lacks."""
    with tempfile.TemporaryDirectory() as folder:
        source = checked.source(pathlib.Path(folder))
        found = checker.Checker(source)
        assert steps.check(found, "SELECT id FROM customers").text.startswith(
            "compiles"
        )
        wrong = steps.check(found, "SELECT nme FROM customers").text
        assert "does not compile: " in wrong and "unknown: nme" in wrong
        quiet = steps.check(found, "SELECT FROM").text
        assert "unknown" not in quiet


def test_tables() -> None:
    """A table's columns are read back from its concept's Schema."""
    body = (
        "# Accounts\n\nWho holds what.\n\n# Schema\n\n"
        "| Column | Type | Notes | Description |\n|---|---|---|---|\n"
        "| `id` | INTEGER | key |  |\n"
        "| `pin` | TEXT | sensitive |  |\n"
        "| `kind` | TEXT |  | Values: a \\| b |\n\n"
        "# Joins\n\n| `x` | y | z | w |\n"
    )
    bound = values.Concept(
        path="bank/accounts",
        kind="SQLite Table",
        body=body,
        binding=values.Binding("bank", "table", "accounts"),
    )
    asset = steps.table(bound)
    assert asset is not None
    assert [column.name for column in asset.columns] == ["id", "pin", "kind"]
    assert asset.columns[0].key and asset.columns[1].sensitive
    assert asset.columns[2].description == "Values: a | b"
    term = values.Concept(path="terms/x", kind="Reference")
    assert steps.table(term) is None
    found = steps.tables([bound, term, bound])
    assert [asset.name for asset in found] == ["accounts"]
    assert steps.cells("not a row") == []
    assert steps.everyone(term)
