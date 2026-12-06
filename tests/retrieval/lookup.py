# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: finding the columns that hold a value a question names."""

import pathlib
import sqlite3
import tempfile

from groundwork.core import errors
from groundwork.core import values
from groundwork.retrieval import lookup
from groundwork.sources import sqlite

SCHEMA = """
CREATE TABLE schools (
    id INTEGER PRIMARY KEY, county TEXT, kind TEXT, code INTEGER,
    secret TEXT
);
INSERT INTO schools VALUES
    (1, 'Alameda', 'charter', 7, 'x1'),
    (2, 'San Mateo', 'district', 8, 'x2'),
    (3, NULL, 'charter', 9, 'x3');
"""
DICTIONARY = "column,description,values\nkind,School kind.,charter or magnet\n"


def database(folder: pathlib.Path) -> pathlib.Path:
    """Writes a small database with its data dictionary.

    Args:
        folder: An empty folder.

    Returns:
        The database file.
    """
    file = folder / "edu.sqlite"
    connection = sqlite3.connect(file)
    connection.executescript(SCHEMA)
    connection.commit()
    connection.close()
    (folder / "descriptions").mkdir()
    (folder / "descriptions" / "schools.csv").write_text(
        DICTIONARY, encoding="utf-8"
    )
    return file


def test_sample() -> None:
    """Listed and sampled values are found; numbers are not sampled."""
    with tempfile.TemporaryDirectory() as folder:
        found = sample(pathlib.Path(folder))
    matches = found.find("How many magnet schools in San Mateo county?")
    assert [(match.text, match.column, match.origin) for match in matches] == [
        ("magnet", "schools.kind", lookup.DICTIONARY),
        ("San Mateo", "schools.county", lookup.DATABASE),
    ]
    assert not found.find("schools with code 7")
    assert not found.find("which x1")
    assert found.find("charter")[0].origin == lookup.DICTIONARY


def sample(folder: pathlib.Path) -> lookup.Lookup:
    """Samples the small database, its secret column concealed.

    Args:
        folder: An empty folder to write the database in.

    Returns:
        The lookup.
    """
    source = sqlite.Sqlite("edu", database(folder))
    assets = [conceal(asset, "secret") for asset in source.survey()]
    return lookup.Lookup.sample(source, assets)


def conceal(asset: values.Asset, hidden: str) -> values.Asset:
    """Marks one column of a table sensitive.

    Args:
        asset: The table.
        hidden: The column to mark.

    Returns:
        The table with that column sensitive.
    """
    columns = tuple(
        values.Column(
            column.name,
            column.kind,
            column.description,
            column.key,
            sensitive=column.name == hidden,
        )
        for column in asset.columns
    )
    return values.Asset(
        source=asset.source,
        name=asset.name,
        kind=asset.kind,
        columns=columns,
    )


class Refusing:
    """A source that refuses every query.

    Attributes:
        name: The source's name.
    """

    name = "refusing"

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Refuses the statement.

        Args:
            statement: Ignored.
            credentials: Ignored.
            limits: Ignored.

        Raises:
            groundwork.core.errors.Denial: Always.
        """
        del statement, credentials, limits
        raise errors.Denial("no")


def test_refused() -> None:
    """A column the source will not read is skipped, not fatal."""
    table = values.Asset(
        source="x",
        name="t",
        kind="table",
        columns=(values.Column("c", "TEXT", "Values: alpha"),),
    )
    found = lookup.Lookup.sample(Refusing(), [table])  # type: ignore[arg-type]
    assert [match.column for match in found.find("alpha")] == ["t.c"]


def test_listed() -> None:
    """Listed values split at punctuation and joining words."""
    assert lookup.listed("Kind. Values: F: female; M = male, other") == [
        "female",
        "male",
        "other",
    ]
    assert lookup.listed("No list here") == []
    assert lookup.textual(values.Column("a", "VARCHAR(20)"))
    assert lookup.textual(values.Column("a", ""))
    assert not lookup.textual(values.Column("a", "REAL"))
    assert lookup.quote('a"b') == '"a""b"'


def test_find() -> None:
    """Longer runs win, filler and numbers are never looked up."""
    found = lookup.Lookup()
    found.add("t.city", ["New York", "York", "the", "2010"])
    found.add("t.alias", ["new york"], lookup.DICTIONARY)
    matches = found.find("Trips from New York to York in 2010")
    assert [(match.text, match.column) for match in matches] == [
        ("New York", "t.city"),
        ("New York", "t.alias"),
        ("York", "t.city"),
    ]
    assert not found.find("the of")
