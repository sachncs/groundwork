# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the SQLite source, on a small database built per test."""

import dataclasses
import datetime
import os
import pathlib
import sqlite3
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import sqlite
from tests.conformance import samplers
from tests.conformance import sketchers
from tests.conformance import sources

SCHEMA = """
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, segment TEXT);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer INTEGER REFERENCES customers,
    status TEXT,
    amount REAL,
    placed TEXT,
    FOREIGN KEY (status) REFERENCES statuses (code)
);
CREATE TABLE statuses (code TEXT PRIMARY KEY, label TEXT);
CREATE TABLE lines (
    "order" INTEGER, line INTEGER, sku TEXT,
    PRIMARY KEY ("order", line)
);
CREATE TABLE notes (
    "order" INTEGER, line INTEGER, text TEXT,
    FOREIGN KEY ("order", line) REFERENCES lines
);
CREATE VIEW totals AS SELECT customer, SUM(amount) AS total
    FROM orders GROUP BY customer;
INSERT INTO customers VALUES (1, 'Ana', 'retail'), (2, 'Ben', 'trade');
INSERT INTO statuses VALUES ('done', 'Done'), ('open', 'Open');
INSERT INTO orders VALUES
    (1, 1, 'done', 10.5, '2026-12-01 10:00:00'),
    (2, 1, 'open', 4.0, '2026-12-02 10:00:00'),
    (3, 2, 'done', 7.0, NULL);
"""
DICTIONARY = (
    "column,description,values\n"
    "STATUS,  Where the order   stands.,done or open\n"
    "amount,The order value.,\n"
    "segment,,retail or trade\n"
    ",ignored,\n"
)
CREDENTIALS = object()


def build(folder: pathlib.Path) -> pathlib.Path:
    """Writes the database and its data dictionary.

    Args:
        folder: Where the database's folder goes.

    Returns:
        The database file.
    """
    home = folder / "shop"
    (home / "descriptions").mkdir(parents=True)
    file = home / "shop.sqlite"
    connection = sqlite3.connect(file)
    connection.executescript(SCHEMA)
    connection.commit()
    connection.close()
    (home / "descriptions" / "Orders.csv").write_text(
        DICTIONARY, encoding="utf-8"
    )
    (home / "descriptions" / "customers.csv").write_text(
        "﻿column,description,values\nsegment,,retail or trade\n",
        encoding="utf-8",
    )
    return file


@pytest.fixture(name="folder")
def place() -> Iterator[pathlib.Path]:
    """Gives an empty folder, removed after the test.

    Yields:
        The folder.
    """
    with tempfile.TemporaryDirectory() as found:
        yield pathlib.Path(found)


@pytest.fixture(name="file")
def fixture(folder: pathlib.Path) -> pathlib.Path:
    """Gives a fresh database file.

    Args:
        folder: An empty folder.

    Returns:
        The database file.
    """
    return build(folder)


def asset(source: sqlite.Sqlite, name: str) -> values.Asset:
    """Finds one surveyed asset.

    Args:
        source: The source.
        name: The asset's name.

    Returns:
        The asset.
    """
    return next(found for found in source.survey() if found.name == name)


def test_conformance(file: pathlib.Path) -> None:
    """The SQLite source honours the Source contract.

    Args:
        file: The database file.
    """
    writes = [
        "DELETE FROM orders",
        "INSERT INTO statuses VALUES ('lost', 'Lost')",
        "UPDATE orders SET amount = 0",
        "DROP TABLE orders",
        "CREATE TABLE extra (id INTEGER)",
        "CREATE TEMP TABLE extra AS SELECT 1",
        "ATTACH DATABASE ':memory:' AS other",
        "PRAGMA user_version = 3",
        "SELECT 1; DELETE FROM orders",
        "BEGIN",
        "VACUUM",
    ]
    source = sqlite.Sqlite("shop", file)
    sources.verify(source, CREDENTIALS, writes)
    surveyed = source.survey()
    marked = [
        dataclasses.replace(
            found,
            columns=tuple(
                dataclasses.replace(column, sensitive=column.name == "name")
                for column in found.columns
            ),
        )
        for found in surveyed
    ]
    restricted = dataclasses.replace(surveyed[0], restricted=True)
    sketchers.verify(source, [*marked, restricted])
    samplers.verify(source, [*marked, restricted])
    rows = sqlite3.connect(file).execute("SELECT COUNT(*) FROM orders")
    assert rows.fetchone() == (3,)


def test_missing(folder: pathlib.Path) -> None:
    """A source must be bound to a file that exists.

    Args:
        folder: An empty folder.
    """
    with pytest.raises(errors.Invalid):
        sqlite.Sqlite("shop", folder / "absent.sqlite")


def test_survey(file: pathlib.Path) -> None:
    """Survey lists tables and views with columns and keys.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    assets = source.survey()
    assert [found.name for found in assets] == [
        "customers",
        "lines",
        "notes",
        "orders",
        "statuses",
        "totals",
    ]
    assert {found.kind for found in assets} == {"table", "view"}
    orders = asset(source, "orders")
    assert orders.source == "shop"
    assert [column.name for column in orders.columns] == [
        "id",
        "customer",
        "status",
        "amount",
        "placed",
    ]
    assert orders.columns[0] == values.Column("id", "INTEGER", key=True)
    assert orders.columns[3].kind == "REAL"
    assert asset(source, "totals").columns[1].kind == ""
    assert [column.key for column in asset(source, "lines").columns] == [
        True,
        True,
        False,
    ]


def test_references(file: pathlib.Path) -> None:
    """Foreign keys name their target column, or the target's key.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    assert asset(source, "orders").references == (
        values.Reference("status", "statuses", "code"),
        values.Reference("customer", "customers", "id"),
    )
    assert asset(source, "notes").references == (
        values.Reference("order", "lines", "order"),
        values.Reference("line", "lines", "line"),
    )


def test_unkeyed(folder: pathlib.Path) -> None:
    """A key citing a table with no primary key names no field.

    Args:
        folder: An empty folder.
    """
    file = folder / "loose.sqlite"
    connection = sqlite3.connect(file)
    connection.executescript(
        "CREATE TABLE parent (code TEXT);"
        "CREATE TABLE child (code TEXT REFERENCES Parent);"
    )
    connection.close()
    source = sqlite.Sqlite("loose", file)
    assert asset(source, "child").references == (
        values.Reference("code", "parent", ""),
    )
    assert asset(source, "child").columns[0].description == ""


def test_generated(folder: pathlib.Path) -> None:
    """A generated column is surveyed like any other column.

    Args:
        folder: An empty folder.
    """
    file = folder / "derived.sqlite"
    connection = sqlite3.connect(file)
    connection.executescript(
        "CREATE TABLE prices (net REAL, gross REAL"
        " GENERATED ALWAYS AS (net * 2) VIRTUAL);"
        "INSERT INTO prices (net) VALUES (1.5);"
    )
    connection.close()
    source = sqlite.Sqlite("derived", file)
    names = [column.name for column in asset(source, "prices").columns]
    assert names == ["net", "gross"]


def test_dictionary(file: pathlib.Path) -> None:
    """The data dictionary beside the file describes columns.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    orders = {
        column.name: column for column in asset(source, "orders").columns
    }
    assert orders["status"].description == (
        "Where the order stands. Values: done or open"
    )
    assert orders["amount"].description == "The order value."
    assert orders["id"].description == ""
    customers = asset(source, "customers").columns
    assert customers[2].description == "Values: retail or trade"
    assert asset(source, "statuses").columns[0].description == ""


def test_undescribed(file: pathlib.Path) -> None:
    """A database with no descriptions folder is still surveyed.

    Args:
        file: The database file.
    """
    folder = file.parent / "descriptions"
    for entry in folder.iterdir():
        entry.unlink()
    folder.rmdir()
    source = sqlite.Sqlite("shop", file)
    assert all(
        not column.description
        for found in source.survey()
        for column in found.columns
    )


def test_fingerprint(file: pathlib.Path) -> None:
    """A described column changes the meaning, not the structure.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    before = source.fingerprint(asset(source, "orders"))
    (file.parent / "descriptions" / "Orders.csv").write_text(
        "column,description,values\nid,The order number.,\n",
        encoding="utf-8",
    )
    after = source.fingerprint(asset(source, "orders"))
    assert before.structure == after.structure
    assert before.meaning != after.meaning
    assert before.identity == after.identity


def test_query(file: pathlib.Path) -> None:
    """A query returns its columns and at most the capped rows.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    receipt = source.query(
        "WITH t AS (SELECT status, amount FROM orders)"
        " SELECT status, SUM(amount) AS total FROM t"
        " GROUP BY status ORDER BY status",
        CREDENTIALS,
        values.Limits(rows=1),
    )
    assert receipt.source == "shop"
    assert receipt.columns == ("status", "total")
    assert receipt.rows == (("done", 17.5),)
    every = source.query(
        "SELECT * FROM totals ORDER BY customer", CREDENTIALS, values.Limits()
    )
    assert every.rows == ((1, 14.5), (2, 7.0))


def test_recursive(file: pathlib.Path) -> None:
    """A recursive common table expression is a read.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    receipt = source.query(
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n"
        " WHERE x < 5) SELECT COUNT(*), MAX(x) FROM n",
        CREDENTIALS,
        values.Limits(),
    )
    assert receipt.rows == ((5, 5),)


def test_faults(file: pathlib.Path) -> None:
    """A missing table drifts and a malformed statement is invalid.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    with pytest.raises(errors.Drift):
        source.query("SELECT * FROM gone", CREDENTIALS, values.Limits())
    with pytest.raises(errors.Invalid):
        source.query("SELECT nothing FROM", CREDENTIALS, values.Limits())
    with pytest.raises(errors.Invalid):
        source.query("SELECT absent FROM orders", CREDENTIALS, values.Limits())


def test_deadline(file: pathlib.Path) -> None:
    """A statement that runs past the deadline is a breach.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file, deadline=0.0)
    with pytest.raises(errors.Breach):
        source.query(
            "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1"
            " FROM n WHERE x < 100000000) SELECT COUNT(*) FROM n",
            CREDENTIALS,
            values.Limits(),
        )


def test_vanished(file: pathlib.Path) -> None:
    """A file removed after binding drifts.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    file.unlink()
    with pytest.raises(errors.Drift):
        source.survey()


def test_authorize(file: pathlib.Path) -> None:
    """Whoever may read the file may read its tables.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    orders = asset(source, "orders")
    assert source.authorize(orders, CREDENTIALS)
    other = values.Asset(source="elsewhere", name="orders", kind="table")
    assert not source.authorize(other, CREDENTIALS)


def test_profile(file: pathlib.Path) -> None:
    """Profile counts rows and re-checks each kind of claim.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    orders = asset(source, "orders")
    holding = (
        values.Claim("values", "status", ("done", "open")),
        values.Claim("unique", "id"),
        values.Claim("containment", "customer", ("customers", "id")),
        values.Claim("containment", "status", ("statuses.code",)),
        values.Claim("freshness", "placed", (str(10**10),)),
    )
    broken = (
        values.Claim("values", "status", ("done",)),
        values.Claim("unique", "customer"),
        values.Claim("containment", "id", ("customers.id",)),
        values.Claim("freshness", "placed", ("60",)),
        values.Claim("freshness", "status"),
    )
    profile = source.profile(orders, holding + broken)
    assert profile.rows == 3
    assert profile.broken == broken
    stamp = datetime.datetime.fromtimestamp(
        os.path.getmtime(file), datetime.timezone.utc
    )
    assert profile.modified == stamp


def test_claims(file: pathlib.Path) -> None:
    """A claim on an unknown column or of an unknown kind is invalid.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    orders = asset(source, "orders")
    for claim in (
        values.Claim("values", "absent"),
        values.Claim("shape", "status"),
        values.Claim("containment", "customer"),
    ):
        with pytest.raises(errors.Invalid):
            source.profile(orders, [claim])
    gone = values.Asset(source="shop", name="gone", kind="table")
    with pytest.raises(errors.Drift):
        source.profile(gone, [])


def test_sketch(file: pathlib.Path) -> None:
    """Each column of a table is sketched; views are not.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    orders = asset(source, "orders")
    found = {sketch.column: sketch for sketch in source.sketch(orders)}
    assert list(found) == ["id", "customer", "status", "amount", "placed"]
    status = found["status"]
    assert (status.rows, status.nulls, status.distinct) == (3, 0, 2)
    assert [count for _, count in status.codes] == [2, 1]
    assert status.low is None and status.high is None
    amount = found["amount"]
    assert (amount.low, amount.high) == (4.0, 10.5)
    assert found["placed"].nulls == 1
    assert not source.sketch(asset(source, "totals"))
    connection = sqlite3.connect(file)
    connection.execute("UPDATE orders SET status = 'shut' WHERE id = 2")
    connection.commit()
    connection.close()
    moved = {sketch.column: sketch for sketch in source.sketch(orders)}
    assert moved["status"].digest != status.digest
    assert moved["status"].codes != status.codes
    assert moved["amount"] == amount


def test_summarize() -> None:
    """Many values keep no codes, and mixed values keep no bounds."""
    many = sqlite.summarize("n", [(number, 1) for number in range(30)])
    assert many.distinct == 30 and not many.codes
    assert (many.low, many.high) == (0.0, 29.0)
    mixed = sqlite.summarize("m", [(None, 2), (1, 1), ("1", 1)])
    assert (mixed.rows, mixed.nulls, mixed.distinct) == (4, 2, 2)
    assert mixed.low is None and len(set(mixed.codes)) == 2
    assert not sqlite.summarize("e", []).rows


def test_unsketched(file: pathlib.Path) -> None:
    """A table gone since the survey drifts.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    orders = asset(source, "orders")
    connection = sqlite3.connect(file)
    connection.execute("DROP VIEW totals")
    connection.execute("DROP TABLE orders")
    connection.commit()
    connection.close()
    with pytest.raises(errors.Drift):
        source.sketch(orders)


def test_samples(file: pathlib.Path) -> None:
    """Each text column's short values are read, sorted and capped.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    connection = sqlite3.connect(file)
    connection.execute(
        "INSERT INTO customers VALUES (3, ?, 'retail'), (4, X'07', NULL)",
        ("x" * 61,),
    )
    connection.commit()
    connection.close()
    customers = asset(source, "customers")
    assert source.samples(customers, 10) == {
        "name": ["Ana", "Ben"],
        "segment": ["retail", "trade"],
    }
    assert len(source.samples(customers, 1)["name"]) == 1
    orders = asset(source, "orders")
    found = source.samples(orders, 10)
    assert found["status"] == ["done", "open"]
    assert "amount" not in found and "id" not in found
    assert len(found["placed"]) == 2
    hidden = dataclasses.replace(
        customers,
        columns=tuple(
            dataclasses.replace(column, sensitive=column.name == "name")
            for column in customers.columns
        ),
    )
    assert list(source.samples(hidden, 10)) == ["segment"]
    shut = dataclasses.replace(customers, restricted=True)
    assert not source.samples(shut, 10)
    assert not source.samples(asset(source, "totals"), 10)


def test_unsampled(file: pathlib.Path) -> None:
    """A table gone since the survey drifts.

    Args:
        file: The database file.
    """
    source = sqlite.Sqlite("shop", file)
    statuses = asset(source, "statuses")
    connection = sqlite3.connect(file)
    connection.execute("DROP TABLE statuses")
    connection.commit()
    connection.close()
    with pytest.raises(errors.Drift):
        source.samples(statuses, 5)


def test_moment() -> None:
    """Stored times are ISO text or seconds since the epoch."""
    utc = datetime.timezone.utc
    assert sqlite.moment(0) == datetime.datetime(1970, 1, 1, tzinfo=utc)
    assert sqlite.moment("2026-12-01T10:00:00+05:30") == datetime.datetime(
        2026, 12, 1, 4, 30, tzinfo=utc
    )
    assert sqlite.moment("soon") is None
    assert sqlite.moment(None) is None
    assert sqlite.moment(True) is None
