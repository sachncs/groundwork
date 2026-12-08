# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: scoring retrieval against held-out gold."""

import dataclasses
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import hint
from groundwork.evaluation.bridge import outline
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves
from groundwork.retrieval import notes
from groundwork.sources import sqlite
from tests.evaluation import bridge


@dataclasses.dataclass(frozen=True, slots=True)
class Bench:
    """The shop corpus with both arms built and its gold settled.

    Attributes:
        table: The table arm's shelf, from full history.
        span: The bridge arm's shelf, from full history, its loop
            of steps readied for the harness arm.
        golds: Each held-out question's gold, by id.
    """

    table: shelves.Shelf
    span: shelves.Shelf
    golds: dict[str, gold.Gold]


@pytest.fixture(name="bench")
def fixture() -> Iterator[Bench]:
    """Builds both arms over the shop and settles its gold.

    Yields:
        The bench.
    """
    with tempfile.TemporaryDirectory() as root:
        found = corpus.Corpus(bridge.make(pathlib.Path(root) / "corpus"))
        store = shelves.Shelves(pathlib.Path(root) / "shelves")
        file = found.file("shop")
        table = store.shelf(file, "table")
        span = store.shelf(file, "harness", found.history("shop"))
        source = sqlite.Sqlite("shop", file)
        yield Bench(
            table,
            span,
            {
                record.name: gold.settle(
                    record, source, table.catalog, found.bridges("shop")
                )
                for record in scoring.held(found, "shop")
            },
        )


def test_held() -> None:
    """The scorer reveals held-out SQL and evidence."""
    with tempfile.TemporaryDirectory() as root:
        found = corpus.Corpus(bridge.make(pathlib.Path(root)))
        revealed = scoring.held(found, "shop")
    assert [record.name for record in revealed] == [
        "t1",
        "t2",
        "t3",
        "t4",
        "t5",
    ]
    assert bridge.CANARY in revealed[-1].sql
    assert revealed[0].evidence


def test_score(bench: Bench) -> None:
    """Definitions recover the evidence that tables cannot.

    Args:
        bench: Both arms and the gold.
    """
    first = bench.golds["t1"]
    table = scoring.score(first, bench.table)
    span = scoring.score(first, bench.span)
    assert table.recall[1] == 1.0 and table.cover
    assert table.evidence == scoring.MISS and span.evidence == scoring.HIT
    assert table.bridged == 1.0
    assert span.retrieved[0].startswith("definitions/shop/")
    assert len(span.recall) == len(scoring.TOPS)
    assert len(span.budget) == len(scoring.BUDGETS)
    second = scoring.score(bench.golds["t2"], bench.span)
    assert second.evidence == scoring.HIT and second.bridged is None
    fifth = scoring.score(bench.golds["t5"], bench.span)
    assert fifth.evidence == scoring.UNSCORED
    plain = dataclasses.replace(
        first, record=dataclasses.replace(first.record, evidence=" ")
    )
    assert scoring.score(plain, bench.span).evidence == scoring.NONE


def test_harness(bench: Bench) -> None:
    """The harness arm ranks and fills by its own loop of steps.

    Args:
        bench: Both arms and the gold.
    """
    first = bench.golds["t1"]
    looped = scoring.score(first, bench.span, "harness")
    assert looped.recall[1] == 1.0
    assert looped.budget == (1.0, 1.0)
    ranked = scoring.rank(first.record.question, bench.span, "harness")
    assert [concept.path for concept in ranked[:10]] == list(looped.retrieved)
    shown = scoring.show(first.record.question, bench.span, "harness", 40)
    assert 0 < sum(note.size for note in shown) <= 40
    bare = dataclasses.replace(bench.span, harness=None)
    with pytest.raises(errors.Invalid, match="no harness"):
        scoring.rank("x", bare, "harness")


def test_fair(bench: Bench) -> None:
    """Words no arm can place rank and show nothing, in every arm.

    Args:
        bench: Both arms and the gold.
    """
    nonsense = "zzqx wibble frobnicate"
    for shelf, arm in (
        (bench.table, shelves.TABLE),
        (bench.span, shelves.BRIDGE),
        (bench.span, shelves.HARNESS),
    ):
        assert not scoring.rank(nonsense, shelf, arm)
        for budget in scoring.BUDGETS:
            assert not scoring.show(nonsense, shelf, arm, budget)


def test_covers(bench: Bench) -> None:
    """Definitions cover their lineage, tables every column, else none.

    Args:
        bench: Both arms and the gold.
    """
    catalog = bench.span.catalog
    active = bench.span.concepts["definitions/shop/active-customers"]
    assert scoring.covers(active, catalog) == frozenset(
        {"customers.status", "customers.*"}
    ) | frozenset(f"customers.{column}" for column in catalog["customers"])
    orders = bench.span.concepts["bigquery/orders"]
    assert "orders.placed" in scoring.covers(orders, catalog)
    assert "orders.*" in scoring.covers(orders, catalog)
    loose = values.Concept(path="glossary/x", kind="Reference")
    assert not scoring.covers(loose, catalog)
    assert not scoring.covers(orders, {})
    assert scoring.recall(frozenset(), frozenset()) == 1.0


def test_packed(bench: Bench) -> None:
    """Every arm fills its budget with notes, never past it.

    Args:
        bench: Both arms and the gold.
    """
    ranked = scoring.rank("customers status amount", bench.table)
    whole = scoring.packed(ranked, bench.table, 10_000)
    assert {note.path for note in whole} == {
        concept.path for concept in ranked if concept.binding
    }
    for limit in (24, 50, 90):
        taken = scoring.packed(ranked, bench.table, limit)
        assert 0 < sum(note.size for note in taken) <= limit
    assert not scoring.packed(ranked, bench.table, 0)
    covered = scoring.union(whole)
    assert {"customers.status", "orders.amount"} <= covered


def test_named(bench: Bench) -> None:
    """A brief of the named columns reaches them at a smaller budget.

    Args:
        bench: Both arms and the gold.
    """
    ranked = scoring.rank("customers status amount", bench.table)
    question = "Which status do customers have?"
    assert "customers.status" in scoring.named(question, ranked, bench.table)
    assert not scoring.named("", ranked, bench.table)

    def least(text: str) -> int:
        """Finds the smallest budget whose notes cover the status.

        Args:
            text: The question.

        Returns:
            The budget.
        """
        return next(
            limit
            for limit in range(1, 400)
            if "customers.status"
            in scoring.union(scoring.packed(ranked, bench.table, limit, text))
        )

    assert least(question) < least("")


def test_refit(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refill that drops more than it had to is grown back.

    At the whole budget the notes and their schema run over by 30;
    cutting the notes by 30 drops them to 40 tokens, though a fill of
    70 would have fit with its schema.

    Args:
        bench: Both arms and the gold.
        monkeypatch: Replaces the fill and the schema it reaches.
    """

    def fill(
        text: str, shelf: object, arm: str, limit: int, ranked: object
    ) -> list[notes.Note]:
        """Fills notes whose size jumps between three steps.

        Args:
            text: The question, unused.
            shelf: The shelf, unused.
            arm: The arm, unused.
            limit: The budget the notes are filled at.
            ranked: The ranked concepts, unused.

        Returns:
            One note of 100, 70 or 40 tokens.
        """
        del text, shelf, arm, ranked
        size = 100 if limit >= 100 else 70 if limit >= 80 else 40
        return [notes.Note("p", "w " * size, frozenset({f"t.c{size}"}))]

    schema = {"t.c100": 30, "t.c70": 10, "t.c40": 10}
    monkeypatch.setattr(scoring, "show", fill)
    monkeypatch.setattr(
        outline, "drawn", lambda assets, covered: "x " * schema[min(covered)]
    )
    taken, drawn = scoring.framed("q", bench.span, shelves.HARNESS, 100)
    assert sum(n.size for n in taken) + outline.size(drawn) == 80


def test_recover(bench: Bench) -> None:
    """Evidence naming only columns is recovered by covering them.

    Args:
        bench: Both arms and the gold.
    """
    first = bench.golds["t1"]
    named = dataclasses.replace(
        first,
        record=dataclasses.replace(
            first.record, evidence="money refers to amount"
        ),
    )
    ranked = scoring.rank(named.record.question, bench.table)
    assert scoring.recover(named, ranked[: scoring.COVER], bench.table) == (
        scoring.HIT,
        "",
    )
    assert scoring.recover(named, [], bench.table) == (scoring.MISS, "")
    fifth = scoring.score(bench.golds["t5"], bench.span)
    assert fifth.reason == hint.PROSE


def test_computes(bench: Bench) -> None:
    """Only a computation that traces derives anything.

    Args:
        bench: Both arms and the gold.
    """
    shelf = bench.span
    table = shelf.concepts["bigquery/orders"]
    assert not scoring.computes(table, shelf)
    broken = values.Concept(
        path="definitions/x",
        kind="Attested Computation",
        extensions={"computation": "SELECT nope FROM orders"},
    )
    assert not scoring.computes(broken, shelf)


def test_found(bench: Bench) -> None:
    """Under "found" every arm's budget pays for its schema alike.

    Args:
        bench: Both arms and the gold.
    """
    first = bench.golds["t1"]
    wanted = gold.wanted(first.found)
    limits = (40, 90, 2000)
    for shelf, arm in (
        (bench.table, shelves.TABLE),
        (bench.span, shelves.BRIDGE),
        (bench.span, shelves.HARNESS),
    ):
        found = scoring.score(first, shelf, arm, limits, outline.FOUND)
        assert len(found.budget) == len(found.covered) == len(limits)
        for place, limit in enumerate(limits):
            covered = frozenset(found.covered[place])
            assert covered <= wanted
            assert found.budget[place] == scoring.recall(wanted, covered)
            assert found.spent[place] <= limit
            taken, drawn = scoring.framed(
                first.record.question, shelf, arm, limit
            )
            spent = sum(note.size for note in taken) + outline.size(drawn)
            assert found.spent[place] == spent
        free = scoring.score(first, shelf, arm, limits)
        assert free.recall == found.recall
        assert found.budget[-1] == 1.0
    assert scoring.framed("zzqx wibble", bench.span, shelves.BRIDGE, 50) == (
        [],
        "",
    )
