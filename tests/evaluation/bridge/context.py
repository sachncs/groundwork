# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: what each arm shows a model, within one shared budget."""

import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import outline
from groundwork.evaluation.bridge import shelves
from groundwork.sources import sqlite
from tests.evaluation import bridge

QUESTION = "What is the total amount spent by active customers?"


@pytest.fixture(name="shop")
def fixture() -> Iterator[tuple[corpus.Corpus, shelves.Shelves]]:
    """Writes the tiny shop corpus with room for bundles.

    Yields:
        The corpus and the shelves its bundles are built on.
    """
    with tempfile.TemporaryDirectory() as root:
        found = corpus.Corpus(bridge.make(pathlib.Path(root) / "corpus"))
        yield found, shelves.Shelves(pathlib.Path(root) / "shelves")


def test_arms(shop: tuple[corpus.Corpus, shelves.Shelves]) -> None:
    """Every arm shows the same schema and only its own notes.

    Args:
        shop: The corpus and its shelves.
    """
    source, store = shop
    file = source.file("shop")
    text = outline.schema(sqlite.Sqlite("shop", file).survey())
    table = store.shelf(file, shelves.TABLE)
    linked = store.shelf(file, shelves.BRIDGE, source.history("shop"))
    looped = store.shelf(file, shelves.HARNESS, source.history("shop"))
    hint = "active customers refers to status = 1"
    found = {
        arm: context.gather(arm, QUESTION, text, shelf, hint)
        for arm, shelf in (
            (context.TABLE, table),
            (context.BRIDGE, linked),
            (context.HARNESS, looped),
            (context.EVIDENCE, None),
            (context.BARE, None),
        )
    }
    assert {entry.schema for entry in found.values()} == {text}
    assert not found[context.BARE].notes
    assert found[context.EVIDENCE].notes == (hint,)
    assert not any("status = 1" in note for note in found["table"].notes)
    assert any("status = 1" in note for note in found["bridge"].notes)
    assert any("status = 1" in note for note in found["harness"].notes)
    assert found[context.HARNESS].spent <= context.BUDGET
    prompt = found[context.BRIDGE].prompt(QUESTION)
    assert prompt.index("Schema:") < prompt.index("Notes:")
    assert prompt.index("Notes:") < prompt.index(QUESTION)
    assert "Notes:" not in found[context.BARE].prompt(QUESTION)
    assert not context.gather(context.EVIDENCE, QUESTION, text).notes


def test_budget(shop: tuple[corpus.Corpus, shelves.Shelves]) -> None:
    """The notes of every arm fit the same budget, briefer when tight.

    Args:
        shop: The corpus and its shelves.
    """
    source, store = shop
    file = source.file("shop")
    linked = store.shelf(file, shelves.BRIDGE, source.history("shop"))
    whole = context.gather(context.BRIDGE, QUESTION, "", linked)
    assert len(whole.notes) > 1
    for limit in (31, 70):
        narrow = context.gather(
            context.BRIDGE, QUESTION, "", linked, budget=limit
        )
        assert 0 < narrow.spent <= limit
    assert narrow.spent < whole.spent
    none = context.gather(context.EVIDENCE, QUESTION, "", None, "a b c", 2)
    assert not none.notes


def test_invalid() -> None:
    """An unknown arm, or a retrieving arm without a bundle, fails."""
    with pytest.raises(errors.Invalid, match="arm"):
        context.gather("oracle", QUESTION, "")
    with pytest.raises(errors.Invalid, match="bundle"):
        context.gather(context.TABLE, QUESTION, "")


def test_reached(shop: tuple[corpus.Corpus, shelves.Shelves]) -> None:
    """Under "found" every arm pays for its schema from one budget.

    Every retrieving arm is fitted the same way: its notes and the
    schema they reach together never exceed the budget, the schema
    holds only the tables its notes reached, and what the context
    reports spending is exactly what the prompt shows. The evidence
    and bare arms reach no table and show no schema.

    Args:
        shop: The corpus and its shelves.
    """
    source, store = shop
    file = source.file("shop")
    stocked = {
        context.TABLE: store.shelf(file, shelves.TABLE),
        context.BRIDGE: store.shelf(
            file, shelves.BRIDGE, source.history("shop")
        ),
        context.HARNESS: store.shelf(
            file, shelves.HARNESS, source.history("shop")
        ),
    }
    for limit in (20, 45, 80, 2000):
        for arm, shelf in stocked.items():
            shown = context.reached(arm, QUESTION, shelf, budget=limit)
            assert shown.counted
            noted = sum(context.size(note) for note in shown.notes)
            assert shown.spent == noted + context.size(shown.schema)
            assert shown.spent <= limit
            tables = {line.split()[2] for line in shown.schema.splitlines()}
            for note in shown.notes:
                for name in ("customers", "orders"):
                    if f"## {name}" in note:
                        assert name in tables
            if not shown.notes:
                assert not shown.schema
    whole = context.reached(context.BRIDGE, QUESTION, stocked[context.BRIDGE])
    assert whole.schema.startswith("CREATE TABLE")
    assert "Schema:" in whole.prompt(QUESTION)
    hint = "active customers refers to status = 1"
    ceiling = context.reached(context.EVIDENCE, QUESTION, None, hint, 30)
    assert ceiling.notes == (hint,) and not ceiling.schema
    assert ceiling.spent == context.size(hint)
    bare = context.reached(context.BARE, QUESTION)
    assert not bare.notes and not bare.schema and bare.spent == 0
    assert "Schema:" not in bare.prompt(QUESTION)
    with pytest.raises(errors.Invalid, match="arm"):
        context.reached("oracle", QUESTION)
    with pytest.raises(errors.Invalid, match="bundle"):
        context.reached(context.HARNESS, QUESTION)
