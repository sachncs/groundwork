# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Outline: the part of a database's schema a context shows.

A reader writes SQL against a schema, written as CREATE TABLE
statements with each column's type, the primary key and the declared
foreign keys. How much of it a context shows is one of two settings:

* "full": every table and column, shown for free; only the notes
  count against the budget. A small database fits, but a warehouse
  of thousands of columns does not;
* "found": only the tables and columns the context's own retrieval
  reached, each table on one compact line, and that text counts
  against the same budget as the notes. A table is reached when a
  note speaks of it, and a column when a note covers it; the primary
  key of every table shown, and the columns that join it to another
  table shown, are shown with it, so the reached tables still join.

An agent that reads tool answers instead of notes reaches the tables
an answer names and the columns of those tables it names; each answer
is followed by the schema it reached for the first time (grown), and
that text is charged like the answer.

fit puts notes and the schema they reach into one budget: the
evaluation fits every arm's context with it under "found", and the
server fits the context it serves with it, so the two are the same.

Nothing in an outline is read from anything but the tables it is
handed and what the notes cover.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.retrieval import outline
    >>> orders = values.Asset(
    ...     source="shop", name="orders", kind="table",
    ...     columns=(values.Column("id", "INTEGER", key=True),
    ...              values.Column("order date", "TEXT"),
    ...              values.Column("note", "TEXT")))
    >>> print(outline.schema([orders]))
    CREATE TABLE orders (
      id INTEGER,
      "order date" TEXT,
      note TEXT,
      PRIMARY KEY (id)
    );
    >>> print(outline.drawn([orders], {"orders.note"}))
    CREATE TABLE orders (id INTEGER, note TEXT, PRIMARY KEY (id));
"""

import dataclasses
import re
from collections.abc import Callable, Collection, Iterable, Sequence

from groundwork.core import lineage
from groundwork.core import values
from groundwork.retrieval import notes
from groundwork.sources import sqlite

FULL = "full"
FOUND = "found"
SCHEMAS = (FULL, FOUND)
EVERY = "*"
STEP = 16
PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def name(text: str) -> str:
    """Writes a table or column name so SQLite reads it back.

    Args:
        text: The name.

    Returns:
        The name as is when it is a plain word that is no keyword;
        else in double quotes.
    """
    if PLAIN.match(text) and text.lower() not in lineage.RESERVED:
        return text
    return sqlite.quote(text)


def clauses(asset: values.Asset) -> list[str]:
    """Writes the clauses of one table's CREATE TABLE statement.

    Args:
        asset: The table.

    Returns:
        Each column with its type, then the primary key and each
        declared foreign key.
    """
    found = [
        f"{name(column.name)} {column.kind}".rstrip()
        for column in asset.columns
    ]
    keys = [name(column.name) for column in asset.columns if column.key]
    if keys:
        joined = ", ".join(keys)
        found.append(f"PRIMARY KEY ({joined})")
    found += [
        f"FOREIGN KEY ({name(link.column)}) REFERENCES"
        f" {name(link.target)} ({name(link.field)})"
        for link in asset.references
    ]
    return found


def table(asset: values.Asset) -> str:
    """Writes one table as a CREATE TABLE statement, a clause a line.

    Args:
        asset: The table.

    Returns:
        The statement.
    """
    body = ",\n".join(f"  {clause}" for clause in clauses(asset))
    return f"CREATE TABLE {name(asset.name)} (\n{body}\n);"


def line(asset: values.Asset) -> str:
    """Writes one table as a CREATE TABLE statement on one line.

    Args:
        asset: The table.

    Returns:
        The statement, its clauses separated by commas.
    """
    joined = ", ".join(clauses(asset))
    return f"CREATE TABLE {name(asset.name)} ({joined});"


def schema(assets: Sequence[values.Asset]) -> str:
    """Writes a database's whole schema.

    Args:
        assets: Its tables and views, as a survey reads them.

    Returns:
        One CREATE TABLE statement per asset, in the order given.
    """
    return "\n".join(table(asset) for asset in assets)


def tables(covered: Iterable[str]) -> set[str]:
    """Lists the tables some covered columns belong to.

    Args:
        covered: Columns as "<table>.<column>", and tables as
            "<table>.*".

    Returns:
        Each table's name.
    """
    return {entry.rsplit(".", 1)[0] for entry in covered if "." in entry}


def sighted(
    assets: Sequence[values.Asset], covered: Collection[str]
) -> list[values.Asset]:
    """Cuts a database's tables down to what a context reached.

    Args:
        assets: The database's tables, as a survey reads them.
        covered: What the context covers: columns as
            "<table>.<column>", and tables as "<table>.*".

    Returns:
        Each table reached, in the survey's order, with only the
        columns covered, its primary key, and the columns that join
        it to another table reached; and only the foreign keys
        between tables reached.
    """
    reached = tables(covered)
    shown = [asset for asset in assets if asset.name in reached]
    ends = {
        (asset.name, link.column)
        for asset in shown
        for link in asset.references
        if link.target in reached
    } | {
        (link.target, link.field)
        for asset in shown
        for link in asset.references
        if link.target in reached
    }
    found = []
    for asset in shown:
        kept = tuple(
            column
            for column in asset.columns
            if column.key
            or f"{asset.name}.{column.name}" in covered
            or (asset.name, column.name) in ends
        )
        links = tuple(
            link for link in asset.references if link.target in reached
        )
        found.append(
            dataclasses.replace(asset, columns=kept, references=links)
        )
    return found


def drawn(assets: Sequence[values.Asset], covered: Collection[str]) -> str:
    """Writes the part of a schema a context reached.

    Args:
        assets: The database's tables, as a survey reads them.
        covered: What the context covers, as sighted reads it.

    Returns:
        One compact CREATE TABLE line per table reached; "" when
        none is.
    """
    return "\n".join(line(asset) for asset in sighted(assets, covered))


def covers(assets: Iterable[values.Asset]) -> frozenset[str]:
    """Lists what an outline shows, as notes list what they cover.

    Args:
        assets: The tables an outline shows, cut as sighted cuts
            them.

    Returns:
        Each "<table>.<column>" shown, and each "<table>.*".
    """
    return frozenset(
        entry
        for asset in assets
        for entry in (
            f"{asset.name}.{EVERY}",
            *(f"{asset.name}.{column.name}" for column in asset.columns),
        )
    )


def named(text: str, assets: Iterable[values.Asset]) -> frozenset[str]:
    """Lists the tables a text names, and the columns of them it names.

    Args:
        text: The text, such as a tool's answer.
        assets: The database's tables.

    Returns:
        Each table named, as "<table>.*", and each of its columns
        named, as "<table>.<column>"; a name counts only whole.
    """
    found = set()
    for asset in assets:
        if not notes.named(text, asset.name):
            continue
        found.add(f"{asset.name}.{EVERY}")
        found.update(
            f"{asset.name}.{column.name}"
            for column in asset.columns
            if notes.named(text, column.name)
        )
    return frozenset(found)


def grown(
    assets: Sequence[values.Asset],
    seen: Collection[str],
    reached: Collection[str],
) -> str:
    """Writes the schema a context reaches for the first time.

    Args:
        assets: The database's tables.
        seen: What the context reached before, as sighted reads it.
        reached: What it reaches now.

    Returns:
        One compact CREATE TABLE line per table that shows a column
        or foreign key it did not show before, holding only those;
        "" when nothing is new.
    """
    before = {
        asset.name: (
            {column.name for column in asset.columns},
            set(asset.references),
        )
        for asset in sighted(assets, seen)
    }
    lines = []
    for asset in sighted(assets, {*seen, *reached}):
        shown, links = before.get(asset.name, (set(), set()))
        fresh = dataclasses.replace(
            asset,
            columns=tuple(
                column for column in asset.columns if column.name not in shown
            ),
            references=tuple(
                link for link in asset.references if link not in links
            ),
        )
        if fresh.columns or fresh.references:
            lines.append(line(fresh))
    return "\n".join(lines)


def size(text: str) -> int:
    """Counts a text's whitespace tokens, as every budget counts them.

    Args:
        text: The text.

    Returns:
        How many whitespace-separated tokens it holds.
    """
    return len(text.split())


def fit(
    show: Callable[[int], Sequence[notes.Note]],
    assets: Sequence[values.Asset],
    budget: int,
) -> tuple[list[notes.Note], str]:
    """Fits some notes and the schema they reach into one budget.

    The notes are filled first at the whole budget; while they and
    the schema they reach together run over it, the notes are filled
    again at a budget smaller by what was run over. Since a smaller
    fill can drop more than it had to, the limits between the one
    that fits and the last that ran over are then halved down to
    within STEP tokens, keeping the largest that fits.

    Args:
        show: Fills the notes within a limit of whitespace tokens,
            returning them in the order they were taken.
        assets: The tables the schema is drawn from.
        budget: The most whitespace tokens the notes and the schema
            may take together.

    Returns:
        The notes, in the order they were taken, and the schema they
        reach, as drawn writes it; nothing when no notes fit.
    """

    def attempt(limit: int) -> tuple[list[notes.Note], str, int]:
        """Fills the notes at one limit and draws their schema.

        Args:
            limit: The budget the notes are filled at.

        Returns:
            The notes, their schema, and how far both together run
            over the whole budget.
        """
        taken = list(show(limit))
        covered = frozenset().union(*(note.covers for note in taken))
        reached = drawn(assets, covered)
        spent = sum(note.size for note in taken) + size(reached)
        return taken, reached, spent - budget

    limit, above = budget, budget + 1
    while True:
        if limit <= 0:
            return [], ""
        taken, reached, over = attempt(limit)
        if over <= 0:
            break
        above, limit = limit, limit - over
    while above - limit > STEP:
        middle = (limit + above) // 2
        tried, found, over = attempt(middle)
        if over <= 0:
            taken, reached, limit = tried, found, middle
        else:
            above = middle
    return taken, reached
