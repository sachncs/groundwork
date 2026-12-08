# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: injecting decoy columns into a copy of a database."""

import pathlib
import random
import sqlite3
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import haystack
from groundwork.sources import sqlite
from tests.evaluation import bridge


@pytest.fixture(name="folder")
def fixture() -> Iterator[pathlib.Path]:
    """Writes the tiny shop corpus in a fresh folder.

    Yields:
        A folder holding the corpus under "corpus".
    """
    with tempfile.TemporaryDirectory() as root:
        bridge.make(pathlib.Path(root) / "corpus")
        yield pathlib.Path(root)


def columns(file: pathlib.Path) -> dict[str, list[values.Column]]:
    """Surveys a database's columns.

    Args:
        file: The database file.

    Returns:
        Each table's columns, by its name.
    """
    return {
        asset.name: list(asset.columns)
        for asset in sqlite.Sqlite(file.stem, file).survey()
    }


def test_synonym(folder: pathlib.Path) -> None:
    """Synonym decoys read like real columns and copy real values.

    Args:
        folder: The corpus's parent folder.
    """
    file = corpus.Corpus(folder / "corpus").file("shop")
    before = file.read_bytes()
    stack = haystack.inject(file, folder / "one", "synonym", 2, seed=7)
    assert file.read_bytes() == before
    assert (stack.real, stack.injected) == (9, 18)
    assert stack.file.name == "shop.sqlite"
    found = columns(stack.file)
    decoys = found["customers"][4:] + found["orders"][5:]
    assert len(decoys) == 18
    for decoy in decoys:
        assert not decoy.name.endswith(("_old", "_v2"))
        assert decoy.description.endswith(".")
    connection = sqlite3.connect(stack.file)
    row = connection.execute("SELECT * FROM customers WHERE id = 1").fetchone()
    connection.close()
    assert set(row[4:]) <= set(row[:4])
    assert stack.file.stat().st_size < 2 * len(before) + 65536
    again = haystack.inject(file, folder / "two", "synonym", 2, seed=7)
    assert columns(again.file) == found


def test_stale(folder: pathlib.Path) -> None:
    """Stale decoys are suffixed, deprecated copies of real columns.

    Args:
        folder: The corpus's parent folder.
    """
    file = corpus.Corpus(folder / "corpus").file("shop")
    stack = haystack.inject(file, folder / "stale", "stale", 1, seed=3)
    decoys = columns(stack.file)["orders"][5:]
    assert decoys and all(
        decoy.description.startswith("Deprecated; superseded by")
        for decoy in decoys
    )
    assert all("_old" in decoy.name or "_v" in decoy.name for decoy in decoys)
    assert haystack.stale(0) == "old"
    assert [haystack.stale(attempt) for attempt in range(1, 5)] == [
        "v2",
        "old2",
        "v3",
        "old3",
    ]


def test_limits(folder: pathlib.Path) -> None:
    """Unknown kinds are refused; wide tables and few words add none.

    Args:
        folder: The corpus's parent folder.
    """
    file = corpus.Corpus(folder / "corpus").file("shop")
    with pytest.raises(errors.Invalid):
        haystack.inject(file, folder / "x", "noise", 1, seed=1)
    with pytest.raises(errors.Invalid):
        haystack.inject(file, folder / "x", "stale", -1, seed=1)
    bare = folder / "bare"
    bare.mkdir()
    connection = sqlite3.connect(bare / "bare.sqlite")
    connection.execute("CREATE TABLE t (a INTEGER)")
    connection.execute("INSERT INTO t VALUES (1)")
    connection.commit()
    connection.close()
    lone = haystack.inject(bare / "bare.sqlite", folder / "y", "synonym", 5, 1)
    assert lone.injected == 0
    stale = haystack.inject(bare / "bare.sqlite", folder / "y", "stale", 3, 1)
    assert stale.injected == 3
    assert (
        (folder / "y" / "descriptions" / "t.csv")
        .read_text(encoding="utf-8")
        .startswith("column,description,values")
    )


def test_name() -> None:
    """A name is never reused, even when every word pair is taken."""
    column = values.Column("a", "TEXT")
    taken = {"x_y", "y_x"}
    chosen = haystack.name(
        "synonym", column, ["x", "y"], taken, random.Random(1)
    )
    assert chosen == "a_2" and "a_2" in taken
    wide = haystack.WIDTH
    assert wide < 2000
