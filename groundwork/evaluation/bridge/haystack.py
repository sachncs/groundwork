# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Haystack: decoy columns that make the right column harder to find.

A real warehouse holds many more columns than any question needs,
and many of them look right. inject copies a database and adds decoy
columns to its tables, one to ten to a hundred times as many as it
really has, so retrieval can be measured as the haystack grows. The
original is never touched.

Decoys come in two kinds, measured apart:

* "synonym" decoys are named and described with words taken from the
  data dictionary and the other columns' names, so they read like
  real columns and no suffix gives them away;
* "stale" decoys are deprecated copies of real columns, named with an
  "_old" or "_v2" suffix and described as superseded.

Each decoy holds a copy of a real column's values, so its data is
plausible, and is described in the copy's data dictionary. A table
takes decoys only up to SQLite's column limit; inject reports how
many it actually added.

Typical use:

    stack = haystack.inject(file, folder, "synonym", 10, seed=7)
    shelf = shelves.shelf(stack.file, "bridge", history)

For example:

    >>> from groundwork.evaluation.bridge import haystack
    >>> sorted(haystack.vocabulary(["Order value, in euros."], ["is_paid"]))
    ['euros', 'order', 'paid']
"""

import csv
import dataclasses
import pathlib
import random
import re
import shutil
import sqlite3
from collections.abc import Iterable, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import sqlite

SYNONYM = "synonym"
STALE = "stale"
KINDS = (SYNONYM, STALE)
SCALES = (1, 10, 100)
WIDTH = 1990
TRIES = 50
WORD = re.compile(r"[a-z][a-z]+")
SHORT = 3
COMMON = frozenset(
    "the and for with from that this are was were has have not its"
    " into per all any each when which who what values value".split()
)
HEADER = ("column", "description", "values")


@dataclasses.dataclass(frozen=True, slots=True)
class Stack:
    """One database copy with decoy columns injected.

    Attributes:
        file: The copy's database file, with its data dictionary
            beside it.
        kind: "synonym" or "stale".
        scale: How many decoys per real column were asked for.
        injected: How many decoy columns were added.
        real: How many real columns the database has.
    """

    file: pathlib.Path
    kind: str
    scale: int
    injected: int
    real: int


def vocabulary(descriptions: Iterable[str], names: Iterable[str]) -> list[str]:
    """Gathers the words a database uses to describe its columns.

    Args:
        descriptions: The column descriptions.
        names: The column names.

    Returns:
        Each word of three or more letters that is not a common word,
        once, in the order first met.
    """
    found: dict[str, None] = {}
    for text in [*descriptions, *(name.replace("_", " ") for name in names)]:
        for word in WORD.findall(text.lower()):
            if len(word) >= SHORT and word not in COMMON:
                found.setdefault(word)
    return list(found)


def copy(file: pathlib.Path, folder: pathlib.Path) -> pathlib.Path:
    """Copies a database and its data dictionary into a folder.

    Args:
        file: The database file.
        folder: The folder to copy into; it is emptied first.

    Returns:
        The copy's database file, under the same name.
    """
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    target = folder / file.name
    shutil.copyfile(file, target)
    described = file.parent / sqlite.FOLDER
    if described.is_dir():
        shutil.copytree(described, folder / sqlite.FOLDER)
    return target


def stale(attempt: int) -> str:
    """Spells the suffix of a stale decoy.

    Args:
        attempt: How many suffixes were already tried for the column.

    Returns:
        "old", "v2", "old2", "v3", "old3" and so on.
    """
    if attempt % 2:
        return f"v{attempt // 2 + 2}"
    return "old" if attempt == 0 else f"old{attempt // 2 + 1}"


def name(
    kind: str,
    column: values.Column,
    words: Sequence[str],
    taken: set[str],
    generator: random.Random,
) -> str:
    """Names one decoy so that it collides with no column of its table.

    Args:
        kind: "synonym" or "stale".
        column: The real column it copies.
        words: The database's vocabulary.
        taken: The lowercase names its table already has; the new
            name is added.
        generator: The seeded source of choices.

    Returns:
        The decoy's name.
    """
    for attempt in range(TRIES):
        if kind == STALE:
            chosen = f"{column.name}_{stale(attempt)}"
        else:
            count = 2 if attempt < TRIES // 2 else 3
            chosen = "_".join(generator.sample(words, min(count, len(words))))
        if chosen.lower() not in taken:
            taken.add(chosen.lower())
            return chosen
    chosen = f"{column.name}_{len(taken)}"
    taken.add(chosen.lower())
    return chosen


def describe(
    kind: str,
    column: values.Column,
    words: Sequence[str],
    generator: random.Random,
) -> str:
    """Describes one decoy in the database's own words.

    Args:
        kind: "synonym" or "stale".
        column: The real column it copies.
        words: The database's vocabulary.
        generator: The seeded source of choices.

    Returns:
        A one-sentence description.
    """
    if kind == STALE:
        said = column.description or f"The {column.name} column."
        return f"Deprecated; superseded by {column.name}. {said}"
    count = min(len(words), generator.randint(4, 8))
    chosen = generator.sample(words, count)
    return " ".join(chosen).capitalize() + "."


def note(
    folder: pathlib.Path, table: str, rows: Sequence[Sequence[str]]
) -> None:
    """Adds decoy descriptions to a table's data dictionary.

    Args:
        folder: The copy's descriptions folder.
        table: The table's name.
        rows: Each decoy's column, description and values.
    """
    folder.mkdir(exist_ok=True)
    wanted = f"{table}.csv".lower()
    file = next(
        (
            entry
            for entry in sorted(folder.iterdir())
            if entry.name.lower() == wanted
        ),
        folder / f"{table}.csv",
    )
    fresh = not file.exists()
    with file.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        if fresh:
            writer.writerow(HEADER)
        writer.writerows(rows)


def inject(
    file: pathlib.Path,
    folder: pathlib.Path,
    kind: str,
    scale: int,
    seed: int,
) -> Stack:
    """Copies a database and injects decoy columns into the copy.

    Decoys are spread over the tables in turn, each copying a real
    column of its table chosen at random.

    Args:
        file: The database file; it is only read.
        folder: An empty folder for the copy.
        kind: "synonym" or "stale".
        scale: Decoys per real column, such as 1, 10 or 100.
        seed: The seed for every random choice.

    Returns:
        The copy, with how many decoys it holds.

    Raises:
        groundwork.core.errors.Invalid: The kind is unknown or the
            scale is negative.
    """
    if kind not in KINDS or scale < 0:
        raise errors.Invalid(f"no {kind!r} haystack at scale {scale}")
    tables = [
        asset
        for asset in sqlite.Sqlite(file.stem, file).survey()
        if asset.kind == "table" and asset.columns
    ]
    real = sum(len(asset.columns) for asset in tables)
    words = vocabulary(
        [column.description for asset in tables for column in asset.columns],
        [column.name for asset in tables for column in asset.columns],
    )
    target = copy(file, folder)
    generator = random.Random(seed)
    added: dict[str, list[tuple[str, values.Column, str]]] = {
        asset.name: [] for asset in tables
    }
    taken = {
        asset.name: {column.name.lower() for column in asset.columns}
        for asset in tables
    }
    wanted = scale * real if len(words) > 1 or kind == STALE else 0
    for position in range(wanted):
        asset = tables[position % len(tables)]
        if len(asset.columns) + len(added[asset.name]) >= WIDTH:
            continue
        column = generator.choice(asset.columns)
        decoy = name(kind, column, words, taken[asset.name], generator)
        added[asset.name].append(
            (decoy, column, describe(kind, column, words, generator))
        )
    connection = sqlite3.connect(target)
    try:
        for table, decoys in added.items():
            if not decoys:
                continue
            for decoy, column, _ in decoys:
                connection.execute(
                    f"ALTER TABLE {sqlite.quote(table)} ADD COLUMN"
                    f" {sqlite.quote(decoy)} {column.kind}"
                )
            assignments = ", ".join(
                f"{sqlite.quote(decoy)} = {sqlite.quote(column.name)}"
                for decoy, column, _ in decoys
            )
            connection.execute(
                f"UPDATE {sqlite.quote(table)} SET {assignments}"
            )
            note(
                target.parent / sqlite.FOLDER,
                table,
                [(decoy, text, "") for decoy, _, text in decoys],
            )
        connection.commit()
    finally:
        connection.close()
    return Stack(
        file=target,
        kind=kind,
        scale=scale,
        injected=sum(len(decoys) for decoys in added.values()),
        real=real,
    )
