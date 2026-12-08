# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: compiling candidate queries against a source, reading no row."""

import pathlib
import sqlite3
import tempfile

from groundwork.core import values
from groundwork.retrieval import checker
from groundwork.sources import sqlite


def source(folder: pathlib.Path) -> sqlite.Sqlite:
    """Writes a one-table database.

    Args:
        folder: An empty folder.

    Returns:
        The source over it.
    """
    file = folder / "shop.sqlite"
    connection = sqlite3.connect(file)
    connection.execute("CREATE TABLE customers (id INTEGER, name TEXT)")
    connection.commit()
    connection.close()
    return sqlite.Sqlite("shop", file)


def test_check() -> None:
    """Good queries compile, bad names are named, writes are refused."""
    with tempfile.TemporaryDirectory() as folder:
        outcomes(checker.Checker(source(pathlib.Path(folder))))


def outcomes(found: checker.Checker) -> None:
    """Checks a good query, bad names, a write and an empty query.

    Args:
        found: The checker over the one-table database.
    """
    assert found.check("SELECT name FROM customers;") == checker.Outcome(True)
    wrong = found.check("SELECT c.nme FROM customers AS c")
    assert not wrong.valid
    assert wrong.unknown == ("c.nme",)
    assert "no such column" in wrong.message
    assert found.check("SELECT id FROM clients").unknown == ("clients",)
    assert not found.check("DELETE FROM customers").valid
    assert found.check("  ") == checker.Outcome(
        False, (), "the query is empty"
    )


class Recorder:
    """A source that compiles everything and keeps who asked.

    Attributes:
        name: The source's name.
        asked: Each statement with the credentials it came with.
    """

    name = "recorder"

    def __init__(self) -> None:
        """Starts with nothing asked."""
        self.asked: list[tuple[str, object]] = []

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Records one statement and returns no rows.

        Args:
            statement: The statement.
            credentials: The caller's credentials.
            limits: Ignored.

        Returns:
            An empty receipt.
        """
        del limits
        self.asked.append((statement, credentials))
        return values.Receipt(source=self.name, statement=statement)


def test_credentials() -> None:
    """The source compiles a query with the caller's credentials."""
    recorder = Recorder()
    found = checker.Checker(recorder)  # type: ignore[arg-type]
    assert found.check("SELECT 1", "ada").valid
    assert recorder.asked == [("EXPLAIN SELECT 1", "ada")]


def test_unknown() -> None:
    """Each engine's way of naming a missing name is read."""
    assert checker.unknown("Unrecognized name: `amt` at [1:8]") == ("amt",)
    assert not checker.unknown("syntax error")
