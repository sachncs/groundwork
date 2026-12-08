# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a database copy where no table or column name means anything."""

import pathlib
import sqlite3
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import execution
from groundwork.evaluation.bridge import rename
from groundwork.evaluation.bridge import scoring
from groundwork.sources import sqlite
from tests.evaluation import bridge


@pytest.fixture(name="folder")
def fixture() -> Iterator[pathlib.Path]:
    """Writes the tiny shop corpus in a fresh folder.

    Yields:
        A folder holding the corpus under "corpus", with room beside
        it.
    """
    with tempfile.TemporaryDirectory() as root:
        bridge.make(pathlib.Path(root) / "corpus")
        yield pathlib.Path(root)


def test_copy(folder: pathlib.Path) -> None:
    """Every name becomes a token; the rows and keys stay the same.

    Args:
        folder: The corpus and room for the copy.
    """
    source = corpus.Corpus(folder / "corpus")
    original = source.file("shop")
    variant = rename.rename(original, folder / "renamed")
    assert variant.file is not None
    assets = sqlite.Sqlite("shop", variant.file).survey()
    assert [asset.name for asset in assets] == ["t1", "t2"]
    assert [column.name for column in assets[1].columns] == [
        "c5",
        "c6",
        "c7",
        "c8",
        "c9",
    ]
    assert assets[1].references[0].target == "t1"
    assert variant.columns[("orders", "state")] == "c8"
    described = {
        column.name: column.description for column in assets[0].columns
    }
    assert described["c3"].startswith("Account status.")
    assert [asset.name for asset in sqlite.Sqlite("x", original).survey()] == [
        "customers",
        "orders",
    ]
    for record in scoring.held(source, "shop") + source.history("shop"):
        try:
            gold = execution.execute(original, record.sql)
        except errors.Error:
            continue
        rows = execution.execute(variant.file, variant.sql(record.sql))
        assert execution.match(gold, rows, execution.ordered(record.sql))
        assert "customers" not in variant.sql(record.sql)


def test_sql() -> None:
    """Aliases, derived tables and stars resolve to the tokens."""
    variant = rename.tokens({"orders": ("id", "amount"), "c1": ("c2",)})
    assert variant.tables == {"c1": "t1", "orders": "t2"}
    found = variant.sql(
        "SELECT s.amount FROM (SELECT o.amount FROM orders AS o) AS s"
        " ORDER BY 1"
    )
    assert "amount" not in found and "orders" not in found
    assert "c3" in found and "t2" in found
    assert "c1" not in variant.sql("SELECT * FROM orders")
    with pytest.raises(errors.Invalid, match="resolve"):
        variant.sql("SELECT nope FROM orders")
    with pytest.raises(errors.Invalid):
        variant.sql("SELECT FROM WHERE")


def test_words() -> None:
    """Prose keeps its values and its ambiguous words."""
    variant = rename.tokens(
        {"customers": ("id", "status"), "orders": ("id", "state")}
    )
    text = "active refers to status = 'status' and `state` = 'D'; id is id"
    assert variant.words(text) == (
        "active refers to status = 'status' and c4 = 'D'; id is id"
    )
    assert variant.words(text, bare=True) == (
        "active refers to c2 = 'status' and c4 = 'D'; id is id"
    )
    assert variant.words("orders.state, orders.nope, [customers]") == (
        "t2.c4, orders.nope, t1"
    )
    assert variant.words('"unknown" stays') == '"unknown" stays'


def test_dictionary() -> None:
    """A dictionary keeps its words, not the columns a table lacks."""
    variant = rename.tokens({"orders": ("id", "state")})
    text = (
        "column,description,values\n"
        "state,Where `state` stands.,'D' is done\n"
        "gone,Dropped.,\n"
    )
    assert variant.dictionary(text, "Orders") == (
        "column,description,values\nc2,Where c2 stands.,'D' is done\n"
    )


def test_clash(folder: pathlib.Path) -> None:
    """Old names that look like tokens never collide with them.

    Args:
        folder: Room for the databases.
    """
    file = folder / "clash.sqlite"
    connection = sqlite3.connect(file)
    connection.executescript(
        "CREATE TABLE t2 (c2 INTEGER, c1 TEXT);"
        "CREATE TABLE t1 (c1 INTEGER);"
        "INSERT INTO t2 VALUES (1, 'a'); INSERT INTO t1 VALUES (9);"
    )
    connection.commit()
    connection.close()
    variant = rename.rename(file, folder / "out")
    assert variant.file is not None
    rows = execution.execute(
        variant.file, variant.sql("SELECT c1, c2 FROM t2")
    )
    assert rows == (("a", 1),)


def test_views(folder: pathlib.Path) -> None:
    """A database with a view, or a rename SQLite refuses, fails.

    Args:
        folder: Room for the databases.
    """
    file = folder / "viewed.sqlite"
    connection = sqlite3.connect(file)
    connection.executescript(
        "CREATE TABLE a (x INTEGER); CREATE VIEW b AS SELECT x FROM a;"
    )
    connection.commit()
    connection.close()
    with pytest.raises(errors.Invalid, match="views"):
        rename.rename(file, folder / "out")
    broken = rename.tokens({"missing": ("x",)})
    with pytest.raises(errors.Invalid, match="no such table"):
        rename.apply(file, broken)
