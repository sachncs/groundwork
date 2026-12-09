# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: finding the columns that hold a value a question names."""

import pathlib
import sqlite3
import tempfile

from groundwork.bundle import samples
from groundwork.core import errors
from groundwork.core import values
from groundwork.retrieval import lookup
from groundwork.sources import sqlite

SCHEMA = """
CREATE TABLE shops (
    id INTEGER PRIMARY KEY, city TEXT, kind TEXT, code INTEGER,
    secret TEXT
);
INSERT INTO shops VALUES
    (1, 'Lisbon', 'kiosk', 7, 'x1'),
    (2, 'Little Harbour', 'outlet', 8, 'x2'),
    (3, NULL, 'kiosk', 9, 'x3');
"""
DICTIONARY = "column,description,values\nkind,Shop kind.,kiosk or flagship\n"


def database(folder: pathlib.Path) -> pathlib.Path:
    """Writes a small database with its data dictionary.

    Args:
        folder: An empty folder.

    Returns:
        The database file.
    """
    file = folder / "shop.sqlite"
    connection = sqlite3.connect(file)
    connection.executescript(SCHEMA)
    connection.commit()
    connection.close()
    (folder / "descriptions").mkdir()
    (folder / "descriptions" / "shops.csv").write_text(
        DICTIONARY, encoding="utf-8"
    )
    return file


def test_sample() -> None:
    """Listed and sampled values are found; numbers are not sampled."""
    with tempfile.TemporaryDirectory() as folder:
        found = sample(pathlib.Path(folder))
    matches = found.find("How many flagship shops in Little Harbour city?")
    assert [(match.text, match.column, match.origin) for match in matches] == [
        ("flagship", "shops.kind", lookup.DICTIONARY),
        ("Little Harbour", "shops.city", lookup.DATABASE),
    ]
    assert not found.find("shops with code 7")
    assert not found.find("which x1")
    assert found.find("kiosk")[0].origin == lookup.DICTIONARY
    assert not found.skipped


def sample(folder: pathlib.Path) -> lookup.Lookup:
    """Samples the small database, its secret column concealed.

    Args:
        folder: An empty folder to write the database in.

    Returns:
        The lookup.
    """
    source = sqlite.Sqlite("shop", database(folder))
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
    """A column the source will not read is skipped and recorded."""
    table = values.Asset(
        source="x",
        name="t",
        kind="table",
        columns=(values.Column("c", "TEXT", "Values: alpha"),),
    )
    found = lookup.Lookup.sample(Refusing(), [table])  # type: ignore[arg-type]
    assert [match.column for match in found.find("alpha")] == ["t.c"]
    assert found.skipped == {"t.c": "Denial: no"}


def test_recorded() -> None:
    """Recorded values are indexed for the columns the bundle shows."""
    shops = values.Asset(
        source="shop",
        name="shops",
        kind="table",
        columns=(
            values.Column("city", "TEXT"),
            values.Column("kind", "TEXT", "Values: kiosk"),
            values.Column("secret", "TEXT", sensitive=True),
        ),
    )
    binding = values.Binding(source="shop", kind="table", name="shops")
    recorded = {
        "city": ["Lisbon"],
        "kind": ["kiosk", "outlet"],
        "secret": ["hidden"],
        "gone": ["Ghost town"],
    }
    concepts = [
        values.Concept(
            path="shop/shops",
            kind="SQLite Table",
            binding=binding,
            extensions={samples.KEY: recorded},
        ),
        values.Concept(
            path="terms/loose",
            kind="Reference",
            extensions={samples.KEY: {"city": ["Porto"]}},
        ),
    ]
    found = lookup.Lookup.recorded(concepts, [shops])
    matches = found.find("kiosk or outlet shops in Lisbon")
    assert [(match.text, match.column, match.origin) for match in matches] == [
        ("kiosk", "shops.kind", lookup.DICTIONARY),
        ("outlet", "shops.kind", lookup.DATABASE),
        ("Lisbon", "shops.city", lookup.DATABASE),
    ]
    for hidden in ("hidden", "Ghost town", "Porto"):
        assert not found.find(hidden)
    assert not found.skipped


def test_listed() -> None:
    """Listed values split at punctuation and joining words."""
    assert lookup.listed("Kind. Values: F: female; M = male, other") == [
        "female",
        "male",
        "other",
    ]
    assert lookup.listed("No list here") == []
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


def test_only() -> None:
    """A narrowed lookup keeps the columns it is told to, no more."""
    found = lookup.Lookup(skipped={"t.big": "too large", "u.big": "slow"})
    found.add("t.city", ["Lisbon"])
    found.add("u.town", ["Lisbon", "Porto"], lookup.DICTIONARY)
    narrowed = found.only(lambda column: column.startswith("u."))
    assert [(m.text, m.column) for m in narrowed.find("Lisbon")] == [
        ("Lisbon", "u.town")
    ]
    assert narrowed.find("Porto")[0].origin == lookup.DICTIONARY
    assert narrowed.skipped == {"u.big": "slow"}
    assert not found.only(lambda column: False).index
    assert len(found.find("Lisbon")) == 2
