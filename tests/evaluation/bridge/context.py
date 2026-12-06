# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: what each arm shows a model, within one shared budget."""

import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import corpus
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


def test_schema() -> None:
    """Odd names are quoted, and keys and references are declared."""
    asset = values.Asset(
        source="shop",
        name="order",
        kind="table",
        columns=(
            values.Column("id", "INTEGER", key=True),
            values.Column("customer", "INTEGER"),
            values.Column("note", ""),
        ),
        references=(values.Reference("customer", "customers", "id"),),
    )
    assert context.schema([asset]) == (
        'CREATE TABLE "order" (\n'
        "  id INTEGER,\n"
        "  customer INTEGER,\n"
        "  note,\n"
        "  PRIMARY KEY (id),\n"
        "  FOREIGN KEY (customer) REFERENCES customers (id)\n"
        ");"
    )


def test_arms(shop: tuple[corpus.Corpus, shelves.Shelves]) -> None:
    """Every arm shows the same schema and only its own notes.

    Args:
        shop: The corpus and its shelves.
    """
    source, store = shop
    file = source.file("shop")
    text = context.schema(sqlite.Sqlite("shop", file).survey())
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
