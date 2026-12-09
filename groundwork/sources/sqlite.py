# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Sqlite: one local database file, read in place and never written.

The Sqlite source binds one SQLite file. A survey reads its tables and
views, their columns, primary keys and declared foreign keys, and the
data dictionary beside the file: descriptions/<table>.csv, with the
columns column, description and values, when it exists. A profile
re-checks the data facts a bundle asserts with small queries, a
sketch summarizes the values each column of a table holds, samples
reads the distinct short values of each text column, and a query
answers a caller's SQL with at most limits.rows rows.

Nothing can write. Every connection opens the file through a mode=ro
URI, and a caller's statement runs under an authorizer that denies
every action except reading, so a write, an ATTACH, a PRAGMA or a
temporary table is refused before it runs. A statement that runs past
the deadline is interrupted. Only Python's own sqlite3 is used.

Typical use:

    >>> from groundwork.sources import sqlite
    >>> sqlite.quote('odd"name')
    '"odd""name"'
    >>> sqlite.moment("2026-12-01 10:00:00").isoformat()
    '2026-12-01T10:00:00+00:00'
"""

import contextlib
import csv
import datetime
import hashlib
import os
import pathlib
import sqlite3
import time
from collections.abc import Iterable, Iterator, Sequence

from groundwork.core import errors
from groundwork.core import texts
from groundwork.core import values
from groundwork.sources import fingerprints
from groundwork.sources import freshness

DIALECT = "sqlite"
DEADLINE = 30.0
STEPS = 1000
FOLDER = "descriptions"
# PRAGMA table_xinfo marks a virtual table's hidden column with 1. A
# generated column (2 or 3) is a real column of the table and is kept.
HIDDEN = 1
TABLES = (
    "SELECT name, type FROM sqlite_master"
    " WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite!_%'"
    " ESCAPE '!' ORDER BY name"
)
COUNT = "SELECT COUNT(*) FROM {table}"
DISTINCT = (
    "SELECT DISTINCT CAST({column} AS TEXT) FROM {table}"
    " WHERE {column} IS NOT NULL LIMIT {count}"
)
UNIQUE = "SELECT COUNT(DISTINCT {column}) = COUNT(*) FROM {table}"
CONTAINED = (
    "SELECT COUNT(*), COUNT(p.value) FROM"
    " (SELECT {column} AS value FROM {table} WHERE {column} IS NOT NULL)"
    " AS c LEFT JOIN (SELECT DISTINCT {field} AS value FROM {target})"
    " AS p ON p.value = c.value"
)
NEWEST = "SELECT MAX({column}) FROM {table}"
SKETCH = "SELECT {column}, COUNT(*) FROM {table} GROUP BY 1 ORDER BY 1"
SAMPLE = (
    "SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL"
    " AND typeof({column}) = 'text' AND length({column}) <= {longest}"
    " LIMIT {limit}"
)
# A column with at most this many distinct values is coded: its sketch
# keeps each value's short hash with its count.
CODES = 20
SHORT = 12
# The actions a caller's statement may take: read rows and columns,
# call functions and recurse through a common table expression.
READS = frozenset(
    (
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
        sqlite3.SQLITE_RECURSIVE,
    )
)
# Words in an SQLite error that mark a refused write.
REFUSALS = (
    "not authorized",
    "authorization denied",
    "readonly",
    "read-only",
    "one statement at a time",
)


def quote(name: str) -> str:
    """Quotes a table or column name as an SQLite identifier.

    Args:
        name: The name as the database spells it.

    Returns:
        The name in double quotes, with inner quotes doubled.
    """
    return '"' + name.replace('"', '""') + '"'


def moment(value: object) -> datetime.datetime | None:
    """Reads a stored time: ISO text or seconds since the epoch.

    Args:
        value: What a column holds, as SQLite returned it.

    Returns:
        The moment, in UTC when it names no zone, or None when the
        value is no time.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
    if not isinstance(value, str):
        return None
    try:
        found = datetime.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if found.tzinfo is None:
        found = found.replace(tzinfo=datetime.timezone.utc)
    return found


def permit(action: int, *names: str | None) -> int:
    """Admits only the actions of a read, as SQLite's authorizer.

    Args:
        action: The SQLite action code.
        *names: The action's arguments, database and trigger names.

    Returns:
        SQLITE_OK for a read, SQLITE_DENY for anything else.
    """
    del names
    return sqlite3.SQLITE_OK if action in READS else sqlite3.SQLITE_DENY


def fault(error: sqlite3.Error) -> errors.Error:
    """Maps an SQLite error onto the Groundwork exception family.

    Args:
        error: The error a statement raised.

    Returns:
        Breach for a refused write or several statements, Drift for
        a table that no longer exists, and Invalid otherwise.
    """
    message = str(error)
    lowered = message.lower()
    if any(word in lowered for word in REFUSALS):
        return errors.Breach(message)
    if "no such table" in lowered:
        return errors.Drift(message)
    return errors.Invalid(message)


def dictionary(file: pathlib.Path) -> dict[str, str]:
    """Reads one table's data dictionary.

    A column's values note follows its description, so the meaning
    of coded values reaches the bundle with it.

    Args:
        file: The table's descriptions CSV.

    Returns:
        Each described column's text, by its lowercase name.
    """
    found: dict[str, str] = {}
    with file.open(encoding="utf-8-sig", errors="replace", newline="") as f:
        for row in csv.DictReader(f):
            column = (row.get("column") or "").strip()
            described = " ".join((row.get("description") or "").split())
            listed = " ".join((row.get("values") or "").split())
            if listed:
                described = f"{described} Values: {listed}".strip()
            if column and described:
                found[column.lower()] = described
    return found


def summarize(
    column: str, groups: Iterable[tuple[object, int]]
) -> values.Sketch:
    """Sketches one column from its values and their counts.

    Args:
        column: The column's name.
        groups: Each distinct value with how many rows hold it, None
            for the rows that hold none, in a stable order.

    Returns:
        The sketch. Values are hashed by their Python form, so the
        number 1 and the text "1" differ, as they do in SQLite.
    """
    rows = nulls = distinct = 0
    digest = hashlib.sha256()
    codes: list[tuple[str, int]] = []
    numbers: list[float] = []
    numeric = True
    for value, count in groups:
        rows += count
        if value is None:
            nulls += count
            continue
        distinct += 1
        text = repr(value)
        digest.update(f"{text}\t{count}\n".encode())
        if distinct <= CODES:
            short = hashlib.sha256(text.encode()).hexdigest()[:SHORT]
            codes.append((short, count))
        if isinstance(value, (int, float)) and numeric:
            numbers.append(float(value))
        else:
            numeric = False
    bounded = numeric and bool(numbers)
    return values.Sketch(
        column=column,
        rows=rows,
        nulls=nulls,
        distinct=distinct,
        digest=digest.hexdigest(),
        low=min(numbers) if bounded else None,
        high=max(numbers) if bounded else None,
        codes=tuple(codes) if distinct <= CODES else (),
    )


class Sqlite:
    """A source bound to one SQLite database file.

    Attributes:
        name: The configured source name.
        path: The database file.
        deadline: The most seconds a caller's statement may run.
        dialect: The SQL dialect statements are written in.
    """

    def __init__(
        self,
        name: str,
        path: str | os.PathLike[str],
        deadline: float = DEADLINE,
    ) -> None:
        """Binds the source to its file.

        Args:
            name: The configured source name.
            path: The database file.
            deadline: The most seconds a caller's statement may run.

        Raises:
            errors.Invalid: The file does not exist.
        """
        self.path = pathlib.Path(path).resolve()
        if not self.path.is_file():
            raise errors.Invalid(f"{path} is not a database file")
        self.name = name
        self.deadline = deadline
        self.dialect = DIALECT

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Opens the file read-only for the length of a block.

        Yields:
            The connection, closed when the block ends.

        Raises:
            errors.Drift: The file can no longer be opened.
        """
        uri = self.path.as_uri() + "?mode=ro"
        try:
            connection = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as error:
            raise errors.Drift(f"{self.path}: {error}") from error
        try:
            yield connection
        finally:
            connection.close()

    def survey(self) -> list[values.Asset]:
        """Reads every table and view, with the data dictionary.

        Returns:
            The assets, ordered by name.
        """
        with self.connect() as connection:
            listed = connection.execute(TABLES).fetchall()
            spellings = {str(name).lower(): str(name) for name, _ in listed}
            return [
                self.read(connection, str(name), str(kind), spellings)
                for name, kind in listed
            ]

    def read(
        self,
        connection: sqlite3.Connection,
        table: str,
        kind: str,
        spellings: dict[str, str],
    ) -> values.Asset:
        """Reads one table's columns, keys and descriptions.

        Args:
            connection: An open connection.
            table: The table's name.
            kind: "table" or "view".
            spellings: Each table's name, by its lowercase name.

        Returns:
            The asset.
        """
        described = self.descriptions(table)
        rows = connection.execute(
            f"PRAGMA table_xinfo({quote(table)})"
        ).fetchall()
        columns = tuple(
            values.Column(
                name=str(row[1]),
                kind=str(row[2] or ""),
                description=described.get(str(row[1]).lower(), ""),
                key=int(row[5]) > 0,
            )
            for row in rows
            if row[6] != HIDDEN
        )
        return values.Asset(
            source=self.name,
            name=table,
            kind=kind,
            columns=columns,
            references=self.references(connection, table, spellings),
        )

    def references(
        self,
        connection: sqlite3.Connection,
        table: str,
        spellings: dict[str, str],
    ) -> tuple[values.Reference, ...]:
        """Reads the foreign keys a table declares.

        A key that names no target column cites the target's primary
        key, as SQLite reads it.

        Args:
            connection: An open connection.
            table: The table's name.
            spellings: Each table's name, by its lowercase name.

        Returns:
            The references, in declaration order.
        """
        listed = connection.execute(
            f"PRAGMA foreign_key_list({quote(table)})"
        ).fetchall()
        found = []
        for row in sorted(listed, key=lambda row: (row[0], row[1])):
            target = spellings.get(str(row[2]).lower(), str(row[2]))
            field = row[4]
            if field is None:
                keys = self.keys(connection, target)
                field = keys[row[1]] if row[1] < len(keys) else ""
            found.append(
                values.Reference(
                    column=str(row[3]), target=target, field=str(field)
                )
            )
        return tuple(found)

    def keys(self, connection: sqlite3.Connection, table: str) -> list[str]:
        """Lists a table's primary key columns, in key order.

        Args:
            connection: An open connection.
            table: The table's name.

        Returns:
            The key columns; none when the table declares no key.
        """
        rows = connection.execute(f"PRAGMA table_info({quote(table)})")
        ranked = sorted((row[5], row[1]) for row in rows if row[5])
        return [str(name) for _, name in ranked]

    def descriptions(self, table: str) -> dict[str, str]:
        """Finds a table's data dictionary beside the database file.

        Args:
            table: The table's name; the file's name matches it in
                any case.

        Returns:
            Each described column's text, by its lowercase name;
            empty when the table has no dictionary.
        """
        folder = self.path.parent / FOLDER
        if not folder.is_dir():
            return {}
        wanted = f"{table}.csv".lower()
        for file in sorted(folder.iterdir()):
            if file.name.lower() == wanted and file.is_file():
                return dictionary(file)
        return {}

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Hashes the asset's identity, structure and meaning.

        Args:
            asset: An asset returned by survey.

        Returns:
            The asset's fingerprint.
        """
        return fingerprints.fingerprint(asset)

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Counts a table's rows and re-checks the asserted claims.

        Args:
            asset: The table to profile.
            claims: The claims to re-check.

        Returns:
            The row count, the file's last write time and the broken
            claims.

        Raises:
            errors.Breach: SQLite refused a check as a write.
            errors.Drift: The table no longer exists.
            errors.Invalid: A claim names an unknown column or kind.
        """
        modified = datetime.datetime.fromtimestamp(
            self.path.stat().st_mtime, datetime.timezone.utc
        )
        with self.connect() as connection:
            try:
                count = connection.execute(
                    COUNT.format(table=quote(asset.name))
                ).fetchone()[0]
                broken = tuple(
                    claim
                    for claim in claims
                    if not self.holds(connection, asset, claim)
                )
            except sqlite3.Error as error:
                raise fault(error) from error
        return values.Profile(
            rows=int(count), modified=modified, broken=broken
        )

    def sketch(self, asset: values.Asset) -> list[values.Sketch]:
        """Summarizes the values of each column of a table.

        Each column is read once, grouped by value. Sensitive columns
        are skipped, and so are views and restricted tables.

        Args:
            asset: The table to sketch.

        Returns:
            One sketch per column sketched, in column order; none for
            a view or a restricted table.

        Raises:
            errors.Breach: SQLite refused a read as a write.
            errors.Drift: The table no longer exists.
            errors.Invalid: SQLite could not read a column.
        """
        if asset.kind != "table" or asset.restricted:
            return []
        table = quote(asset.name)
        found = []
        with self.connect() as connection:
            for column in asset.columns:
                if column.sensitive:
                    continue
                statement = SKETCH.format(
                    column=quote(column.name), table=table
                )
                try:
                    groups = connection.execute(statement)
                    found.append(summarize(column.name, groups))
                except sqlite3.Error as error:
                    raise fault(error) from error
        return found

    def samples(self, asset: values.Asset, limit: int) -> dict[str, list[str]]:
        """Reads the distinct short values of each text column.

        Each text column is read once, over one connection, for at
        most limit distinct values of at most texts.LONGEST
        characters. Sensitive columns are skipped, and a restricted
        table or view is not read at all.

        Args:
            asset: The table or view to sample.
            limit: The most distinct values read per column.

        Returns:
            The sorted values of each text column that holds any, by
            its name; empty for a restricted asset.

        Raises:
            errors.Breach: SQLite refused a read as a write.
            errors.Drift: The table no longer exists.
            errors.Invalid: SQLite could not read a column.
        """
        if asset.restricted:
            return {}
        table = quote(asset.name)
        found = {}
        with self.connect() as connection:
            for column in asset.columns:
                if column.sensitive or not texts.textual(column):
                    continue
                statement = SAMPLE.format(
                    column=quote(column.name),
                    table=table,
                    longest=texts.LONGEST,
                    limit=int(limit),
                )
                try:
                    rows = connection.execute(statement).fetchall()
                except sqlite3.Error as error:
                    raise fault(error) from error
                held = sorted({str(row[0]) for row in rows})
                if held:
                    found[column.name] = held
        return found

    def holds(
        self,
        connection: sqlite3.Connection,
        asset: values.Asset,
        claim: values.Claim,
    ) -> bool:
        """Rules whether one claim still holds.

        Args:
            connection: An open connection.
            asset: The table the claim is about.
            claim: The claim.

        Returns:
            True when the claim holds.

        Raises:
            errors.Invalid: The claim names an unknown column or kind.
        """
        if claim.column not in {column.name for column in asset.columns}:
            raise errors.Invalid(f"{asset.name} has no {claim.column!r}")
        column, table = quote(claim.column), quote(asset.name)
        if claim.kind == "values":
            statement = DISTINCT.format(
                column=column, table=table, count=len(claim.expected) + 1
            )
            found = {row[0] for row in connection.execute(statement)}
            return found == set(claim.expected)
        if claim.kind == "unique":
            statement = UNIQUE.format(column=column, table=table)
            return bool(connection.execute(statement).fetchone()[0])
        if claim.kind == "containment":
            return self.contained(connection, column, table, claim)
        if claim.kind == "freshness":
            statement = NEWEST.format(column=column, table=table)
            newest = moment(connection.execute(statement).fetchone()[0])
            now = datetime.datetime.now(datetime.timezone.utc)
            return not freshness.stale(claim, newest, now)
        raise errors.Invalid(f"unknown claim kind {claim.kind!r}")

    def contained(
        self,
        connection: sqlite3.Connection,
        column: str,
        table: str,
        claim: values.Claim,
    ) -> bool:
        """Rules whether every value of a column appears in its target.

        Args:
            connection: An open connection.
            column: The quoted child column.
            table: The quoted child table.
            claim: A containment claim whose expected value is the
                target as ("table", "column") or ("table.column",).

        Returns:
            True when every non-null value is found in the target.

        Raises:
            errors.Invalid: The claim does not name a target column.
        """
        if len(claim.expected) == 2:
            target, field = claim.expected
        elif len(claim.expected) == 1 and "." in claim.expected[0]:
            target, field = claim.expected[0].rsplit(".", 1)
        else:
            raise errors.Invalid(f"containment {claim.column!r} has no target")
        statement = CONTAINED.format(
            column=column,
            table=table,
            field=quote(field),
            target=quote(target),
        )
        total, found = connection.execute(statement).fetchone()
        return int(total) == int(found)

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Reports whether the file the asset lives in may be read.

        A local file has no per-caller grants: whoever may read the
        file may read every table in it.

        Args:
            asset: The table in question.
            credentials: Ignored; the file's permissions decide.

        Returns:
            True when the asset belongs to this source and this
            process may read the file.
        """
        del credentials
        return asset.source == self.name and os.access(self.path, os.R_OK)

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Runs a caller's read-only statement.

        The statement runs under an authorizer that denies every
        action but reading, on a connection opened read-only, so any
        write is refused before it runs. It is interrupted once it
        has run for the deadline.

        Args:
            statement: One SQL statement.
            credentials: Ignored; the file's permissions decide.
            limits: The caps the call must obey; rows applies.

        Returns:
            The receipt, with at most limits.rows rows.

        Raises:
            errors.Breach: The statement would write, holds more than
                one statement, or ran past the deadline.
            errors.Drift: A table the statement names no longer
                exists.
            errors.Invalid: SQLite rejected the statement otherwise.
        """
        del credentials
        stop = time.monotonic() + self.deadline
        with self.connect() as connection:
            connection.set_authorizer(permit)
            connection.set_progress_handler(
                lambda: time.monotonic() > stop, STEPS
            )
            try:
                cursor = connection.execute(statement)
                rows = cursor.fetchmany(limits.rows)
            except sqlite3.OperationalError as error:
                if time.monotonic() > stop:
                    raise errors.Breach(
                        f"ran past {self.deadline} seconds"
                    ) from error
                raise fault(error) from error
            except sqlite3.Error as error:
                raise fault(error) from error
            columns = tuple(
                str(entry[0]) for entry in cursor.description or ()
            )
        return values.Receipt(
            source=self.name,
            statement=statement,
            columns=columns,
            rows=tuple(tuple(row) for row in rows),
        )
