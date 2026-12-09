# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: retrieval's own loop, step by step, within a budget."""

import dataclasses
import json
import os
import pathlib
import subprocess
import sys

from groundwork.bundle import definition
from groundwork.core import values
from groundwork.retrieval import graph
from groundwork.retrieval import harness
from groundwork.retrieval import lookup
from groundwork.retrieval import terms

FILLER = " ".join(["note"] * 60)
ASSETS = (
    values.Asset(
        source="shop",
        name="customers",
        kind="table",
        columns=(
            values.Column("id", "INTEGER", key=True),
            values.Column("name", "TEXT", "The customer's full name."),
            values.Column("city", "TEXT", "Where the customer lives."),
            values.Column("segment", "TEXT", "Values: retail, trade"),
        ),
    ),
    values.Asset(
        source="shop",
        name="orders",
        kind="table",
        columns=(
            values.Column("id", "INTEGER", key=True),
            values.Column("customer", "INTEGER"),
            values.Column("amount", "REAL", "The order's value."),
        ),
    ),
    values.Asset(
        source="shop",
        name="audits",
        kind="table",
        columns=(values.Column("entry", "TEXT"),),
    ),
)


def table(name: str, joins: list[dict[str, str]]) -> values.Concept:
    """Builds a table's concept, its body long enough to need a brief.

    Args:
        name: The table's name.
        joins: Its joins, as x-groundwork-joins lists them.

    Returns:
        The concept.
    """
    return values.Concept(
        path=f"shop/{name}",
        kind="SQLite Table",
        title=name,
        description=f"The table {name}.",
        body=f"# {name}\n\n{FILLER}",
        binding=values.Binding("shop", "table", name),
        extensions={graph.JOINS: joins},
    )


CONCEPTS = (
    table(
        "orders",
        [{"column": "customer", "target": "customers", "field": "id"}],
    ),
    table("customers", []),
    table("audits", []),
    values.Concept(
        path="terms/spend",
        kind="Attested Computation",
        title="Total spend",
        description="The sum of orders.amount, over orders.",
        body=f"# Total spend\n\n{FILLER}",
        tags=("total spend",),
        extensions={
            definition.COMPUTATION: "SELECT SUM(orders.amount) FROM orders",
            definition.KEY: {
                "source": "shop",
                "tables": ["orders"],
                "columns": ["orders.amount"],
            },
        },
    ),
)
QUESTION = "What is the total spend of retail customers in Lisbon?"
SIDES = {
    "orchards": ("apple", "blossom", "cider", "pruning", "ladder"),
    "vineyards": ("grape", "trellis", "wine", "cellar", "barrel"),
    "pastures": ("cattle", "fence", "hay", "trough", "clover"),
    "apiaries": ("bee", "hive", "honey", "smoker", "wax"),
}
SEEDS = ("0", "1")
ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = "from tests.retrieval import harness; print(harness.ranking())"


def made() -> harness.Harness:
    """Readies the loop over the small shop bundle.

    Returns:
        The harness, its lookup holding the customers' cities.
    """
    found = lookup.Lookup.listed(ASSETS)
    found.add("customers.city", ["Lisbon", "Porto"])
    return harness.Harness(CONCEPTS, ASSETS, found)


def test_gather() -> None:
    """Each step runs once, in order, and the notes fit the budget."""
    gathering = made().gather(QUESTION, 400)
    names = [step.name for step in gathering.steps]
    assert names[:4] == ["terms", "search", "values", "expand"]
    assert names[-2:] == ["joins", "fill"]
    steps = {step.name: step for step in gathering.steps}
    assert "Lisbon" in steps["terms"].found
    assert steps["search"].found[0] == "terms/spend"
    assert set(steps["values"].found) == {
        "retail -> customers.segment",
        "Lisbon -> customers.city",
    }
    assert steps["joins"].found == ("customers.id = orders.customer",)
    assert gathering.spent == steps["fill"].spent <= 400
    shown = set().union(*(note.covers for note in gathering.notes))
    assert {
        "customers.city",
        "customers.segment",
        "orders.amount",
        "orders.customer",
        "customers.id",
    } <= shown
    assert gathering.ranked[0] in {"shop/customers", "terms/spend"}
    assert made().gather(QUESTION, 400) == gathering
    assert steps["values"].given == QUESTION


def test_unread() -> None:
    """The values step records how many columns went unread."""
    found = lookup.Lookup(skipped={"orders.note": "Timeout: slow"})
    gathering = harness.Harness(CONCEPTS, ASSETS, found).gather(QUESTION, 400)
    steps = {step.name: step for step in gathering.steps}
    assert steps["values"].given == f"{QUESTION} [1 columns unread]"


def test_budget() -> None:
    """A small budget shows briefs; a large one the full bodies."""
    loop = made()
    small = loop.gather(QUESTION, 60)
    assert 0 < small.spent <= 60
    assert all("note note" not in note.text for note in small.notes)
    large = loop.gather(QUESTION, 5000)
    assert sum("note note" in note.text for note in large.notes) == 4
    assert not loop.gather(QUESTION, 0).notes


def test_quiet() -> None:
    """A question no step can place gathers and ranks nothing."""
    gathering = made().gather("zzz qqq", 1000)
    assert [step.found for step in gathering.steps[1:3]] == [(), ()]
    assert not gathering.notes
    assert not gathering.ranked


def test_found() -> None:
    """Only what the steps reached is ranked or shown, at any budget."""
    gathering = made().gather("Which customers live in Lisbon?", 5000)
    assert "shop/audits" not in gathering.ranked
    assert "shop/audits" not in {note.path for note in gathering.notes}
    assert "shop/customers" in gathering.ranked
    alone = harness.Harness(CONCEPTS[:1], ASSETS[1:2])
    assert alone.lookup.index == {}
    assert alone.covers("nowhere") == frozenset()


def test_view() -> None:
    """A view holds the fill to what it admits; the rest shadow none."""
    customers = dataclasses.replace(
        CONCEPTS[1], extensions={graph.ALTERNATIVES: ["shop/orders"]}
    )
    concepts = (CONCEPTS[0], customers, *CONCEPTS[2:])
    loop = harness.Harness(concepts, ASSETS, made().lookup)
    whole = loop.gather(QUESTION, 400)
    assert "shop/orders" not in {note.path for note in whole.notes}

    def view(concept: values.Concept) -> bool:
        """Hides the customers table.

        Args:
            concept: Any concept.

        Returns:
            False for the customers table's concept only.
        """
        return concept.path != customers.path

    seen = loop.gather(QUESTION, 400, view)
    shown = {note.path for note in seen.notes}
    assert customers.path not in shown | set(seen.ranked)
    assert "shop/orders" in shown
    assert 0 < seen.spent <= 400
    assert seen.ranked == tuple(
        path for path in whole.ranked if path != customers.path
    )


def test_dangling() -> None:
    """A join through a table no concept binds never breaks the loop."""
    store = [{"column": "customer", "target": "stores", "field": "id"}]
    loop = harness.Harness(
        (table("orders", store), table("customers", store)), ASSETS
    )
    gathering = loop.gather("total amount of customers by city", 400)
    steps = {step.name: step for step in gathering.steps}
    assert steps["joins"].given == "customers, orders"
    assert not steps["joins"].found
    assert gathering.notes


def farm() -> harness.Harness:
    """Readies the loop over a farm whose sides mirror one another.

    Each side is a table and five definitions over it, titled by
    ever fewer of the side's five words, so the words weigh apart.
    Every side's words are spread alike, so the sides tie exactly
    and only their IDs may order them.

    Returns:
        The harness.
    """
    assets = []
    concepts = []
    for name, words in SIDES.items():
        assets.append(
            values.Asset(
                source="farm",
                name=name,
                kind="table",
                columns=(
                    values.Column("id", "INTEGER", key=True),
                    values.Column("tonnes", "REAL", "Weight picked."),
                ),
            )
        )
        concepts.append(
            values.Concept(
                path=f"farm/{name}",
                kind="SQLite Table",
                title=name,
                body=f"# {name}",
                binding=values.Binding("farm", "table", name),
            )
        )
        for place in range(len(words)):
            concepts.append(
                values.Concept(
                    path=f"terms/{name}/{place}",
                    kind="Attested Computation",
                    title=" ".join(words[place:]),
                    extensions={
                        definition.COMPUTATION: (
                            f"SELECT SUM(tonnes) FROM {name}"
                        ),
                        definition.KEY: {
                            "source": "farm",
                            "tables": [name],
                            "columns": [f"{name}.tonnes"],
                        },
                    },
                )
            )
    return harness.Harness(concepts, assets)


def ranking() -> str:
    """Gathers every side's words on the farm, at a few budgets.

    Returns:
        The ranked candidates, the notes taken and each step's
        findings at each budget, as JSON.
    """
    loop = farm()
    question = " ".join(word for words in SIDES.values() for word in words)
    found = []
    for budget in (40, 200, 2000):
        gathering = loop.gather(question, budget)
        found.append(
            {
                "ranked": gathering.ranked,
                "notes": [note.path for note in gathering.notes],
                "steps": [step.found for step in gathering.steps],
            }
        )
    return json.dumps(found)


def test_seeds() -> None:
    """The same question ranks and fills alike under any hash seed."""
    runs = [
        subprocess.run(
            [sys.executable, "-c", SCRIPT],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in SEEDS
    ]
    assert runs[0] == runs[1]
    first = json.loads(runs[0])[-1]["ranked"]
    assert first[:2] == ["terms/apiaries/0", "farm/apiaries"]


def test_named() -> None:
    """A column the question names is weighed in its best tables."""
    members = values.Asset(
        source="shop",
        name="members",
        kind="table",
        columns=(
            values.Column("id", "INTEGER", key=True),
            values.Column("home_city", "TEXT"),
            values.Column("home_city_old", "TEXT"),
            values.Column("score", "REAL"),
        ),
    )
    loop = harness.Harness([table("members", [])], (members,))
    tally = harness.Tally()
    tally.lift("members.*", 0.8)
    loop.named(terms.extract("Which city do most members live in?"), tally)
    step = tally.steps[-1]
    assert step.name == "named"
    assert set(step.found) == {"members.home_city", "members.home_city_old"}
    assert tally.weights["members.home_city"] == harness.NAMED * 0.8
    assert "members.score" not in tally.weights
    empty = harness.Tally()
    loop.named(terms.extract("Which city?"), empty)
    assert empty.steps[-1].found == ()


def test_tight() -> None:
    """A table with many weighed columns has a brief of its heaviest."""
    wide = values.Asset(
        source="shop",
        name="wide",
        kind="table",
        columns=tuple(
            values.Column(f"c{place}", "TEXT") for place in range(40)
        ),
    )
    loop = harness.Harness([table("wide", [])], (wide,))
    tally = harness.Tally()
    tally.lift("wide.*", 1.0)
    tally.lift("shop/wide", 1.0)
    tally.lift("wide.c0", 1.0)
    for place in range(1, 40):
        tally.lift(f"wide.c{place}", 0.1)
    briefs = [
        note for note in loop.candidates(tally) if note.path == "shop/wide"
    ]
    tight = frozenset({"wide.*", "wide.c0"})
    assert any(note.covers == tight for note in briefs)
    assert any(len(note.covers) == 41 for note in briefs)


def test_owner() -> None:
    """A column's table is read from the survey, else from the graph."""
    dotted = values.Asset(
        source="warehouse",
        name="acme.sales.orders",
        kind="table",
        columns=(values.Column("id", "INT64", key=True),),
    )
    loop = harness.Harness([table("acme.sales.orders", [])], (dotted,))
    assert loop.owner("acme.sales.orders.id") == "acme.sales.orders"
    assert loop.owner("acme.sales.orders.extra.part") == "acme.sales.orders"
    assert loop.owner("elsewhere.table.column") == "elsewhere.table"


def test_answer() -> None:
    """A question's cue weighs the date or name column it implies."""
    tables = (
        values.Asset(
            source="shop",
            name="members",
            kind="table",
            columns=(
                values.Column("id", "INTEGER", key=True),
                values.Column("forename", "TEXT"),
                values.Column("joined", "DATE"),
                values.Column("dob", "TEXT"),
                values.Column("city", "TEXT"),
            ),
        ),
        values.Asset(
            source="shop",
            name="audits",
            kind="table",
            columns=(values.Column("entry", "TEXT"),),
        ),
    )
    loop = harness.Harness([table("members", []), table("audits", [])], tables)
    tally = harness.Tally()
    tally.lift("members.*", 1.0)
    loop.answer(
        terms.extract("What is the name of members who joined in 1999?"), tally
    )
    step = tally.steps[-1]
    assert step.name == "answer"
    assert step.given == "date, name"
    assert set(step.found) == {
        "members.forename",
        "members.joined",
        "members.dob",
    }
    assert tally.weights["members.dob"] == harness.CUE
    quiet = harness.Tally()
    quiet.lift("members.*", 1.0)
    loop.answer(terms.extract("How many members live in Porto?"), quiet)
    assert quiet.steps[-1].found == ()


def test_narrowed() -> None:
    """A narrowed harness gathers as one built over its part alone."""
    whole = made()
    kept = [c for c in CONCEPTS if c.path != "shop/customers"]
    narrowed = whole.narrowed(kept)
    alone = harness.Harness(
        kept,
        [asset for asset in ASSETS if asset.name != "customers"],
        lookup.Lookup.listed(ASSETS).only(
            lambda column: not column.startswith("customers.")
        ),
    )
    assert narrowed.gather(QUESTION, 400) == alone.gather(QUESTION, 400)
    assert set(narrowed.scribe.assets) == {"orders", "audits"}
    assert not narrowed.lookup.find("Lisbon")
    assert whole.lookup.find("Lisbon")
    assert narrowed.search.clock is whole.search.clock
