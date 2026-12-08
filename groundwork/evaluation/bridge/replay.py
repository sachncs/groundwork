# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Replay: whether watch flags what a change to a database breaks.

A copy of a database is changed in one of three ways: a column is
renamed, a column is dropped, or one coded value a filter tests is
remapped to a new code. What the change really breaks is decided
without lineage: every held-out question's gold SQL and every
definition's computation is run before and after, and an item is
affected when it now fails or its result rows differ as a multiset.
Only items that ran before count.

What watch flags is decided the way watch decides it: the changed
copy is surveyed against the bundle built from the original, each
change it finds is classified, and impact lists the definitions and
questions it reaches. Comparing the two gives the precision and
recall of watch's impact for each kind of change, and the spurious
items: flagged, though what they return did not change. A remap
keeps every name and type, so watch sees it only when the bundle
recorded sketches of its columns' values.

The column changed is the one the most sound gold statements read,
skipping key columns, and the next one when SQLite refuses the
change; the code remapped is the value the most gold filters test
a column for equality with.

Typical use:

    outcome = replay.replay(file, folder, "drop", golds, shelf)
    outcome.truth, outcome.flagged

For example:

    >>> from groundwork.evaluation.bridge import replay
    >>> replay.Outcome("drop", "shop", 4, ("a", "b"), ("b", "c")).hits()
    1
"""

import collections
import dataclasses
import pathlib
import sqlite3
from collections.abc import Mapping, Sequence

from sqlglot import exp

from groundwork.bundle import bundle as bundles
from groundwork.bundle import definition
from groundwork.core import errors
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import haystack
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import shelves
from groundwork.sources import sqlite
from groundwork.watch import impact
from groundwork.watch import watcher

RENAME = "rename"
DROP = "drop"
REMAP = "remap"
KINDS = (RENAME, DROP, REMAP)
RENAMED = "renamed"


@dataclasses.dataclass(frozen=True, slots=True)
class Plan:
    """One change to make to a copy of a database.

    Attributes:
        kind: "rename", "drop" or "remap".
        table: The table changed.
        column: The column changed.
        code: For a remap, the literal of the code remapped, as SQL.
    """

    kind: str
    table: str
    column: str
    code: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class Outcome:
    """What one change broke, and what watch flagged.

    Attributes:
        kind: "rename", "drop" or "remap".
        target: What was changed, such as "customers.name" or
            "customers.status = 1".
        total: How many questions and definitions ran before the
            change.
        truth: The items the change really affected, sorted.
        flagged: The items watch flagged, sorted.
        changes: The kinds of change watch found, sorted.
    """

    kind: str
    target: str
    total: int
    truth: tuple[str, ...] = ()
    flagged: tuple[str, ...] = ()
    changes: tuple[str, ...] = ()

    def hits(self) -> int:
        """Counts the affected items watch flagged.

        Returns:
            The size of the overlap of truth and flagged.
        """
        return len(set(self.truth) & set(self.flagged))


def columns(golds: Sequence[gold.Gold], keys: Sequence[str]) -> list[str]:
    """Ranks the columns a column change should target.

    Args:
        golds: The sound gold questions.
        keys: The qualified key columns, which are skipped.

    Returns:
        The qualified columns the gold statements read, the most
        read first, then by name.
    """
    counts = collections.Counter(
        column for settled in golds for column in settled.found.columns
    )
    return sorted(
        (column for column in counts if column not in keys),
        key=lambda column: (-counts[column], column),
    )


def codes(golds: Sequence[gold.Gold], dialect: str) -> list[tuple[str, str]]:
    """Ranks the coded values gold filters test for equality.

    Args:
        golds: The sound gold questions.
        dialect: The SQL dialect of their filters.

    Returns:
        Each qualified column with the literal it is compared with,
        as SQL, the most tested first, then by text.
    """
    counts: collections.Counter[tuple[str, str]] = collections.Counter()
    for settled in golds:
        for text in settled.found.filters:
            node = novelty.node(text, dialect)
            if not isinstance(node, exp.EQ):
                continue
            sides = (node.this, node.expression)
            column = next(
                (side for side in sides if isinstance(side, exp.Column)), None
            )
            literal = next(
                (side for side in sides if isinstance(side, exp.Literal)), None
            )
            if column is None or literal is None or not column.table:
                continue
            counts[(f"{column.table}.{column.name}", literal.sql())] += 1
    return sorted(counts, key=lambda pair: (-counts[pair], pair))


def plans(
    kind: str, golds: Sequence[gold.Gold], keys: Sequence[str], dialect: str
) -> list[Plan]:
    """Lists the changes of one kind to try, best first.

    Args:
        kind: "rename", "drop" or "remap".
        golds: The sound gold questions.
        keys: The qualified key columns.
        dialect: The SQL dialect of the gold SQL.

    Returns:
        The plans.

    Raises:
        groundwork.core.errors.Invalid: The kind is unknown.
    """
    if kind not in KINDS:
        raise errors.Invalid(f"no {kind!r} change to replay")
    if kind == REMAP:
        listed = codes(golds, dialect)
    else:
        listed = [(column, "") for column in columns(golds, keys)]
    found = []
    for qualified, code in listed:
        table, column = qualified.rsplit(".", 1)
        found.append(Plan(kind, table, column, code))
    return found


def apply(file: pathlib.Path, plan: Plan) -> None:
    """Makes one change to a database copy.

    A rename appends "_renamed" to the column's name; a remap moves
    every row holding the code to a code no row holds: one more than
    the column's largest number, or the text with "*" appended.

    Args:
        file: The copy's database file; it is written.
        plan: The change.

    Raises:
        sqlite3.Error: SQLite refused the change.
    """
    table, column = sqlite.quote(plan.table), sqlite.quote(plan.column)
    if plan.kind == RENAME:
        renamed = sqlite.quote(f"{plan.column}_{RENAMED}")
        sql = f"ALTER TABLE {table} RENAME COLUMN {column} TO {renamed}"
    elif plan.kind == DROP:
        sql = f"ALTER TABLE {table} DROP COLUMN {column}"
    elif plan.code.startswith("'"):
        sql = (
            f"UPDATE {table} SET {column} = {column} || '*'"
            f" WHERE {column} = {plan.code}"
        )
    else:
        sql = (
            f"UPDATE {table} SET {column} ="
            f" (SELECT MAX({column}) FROM {table}) + 1"
            f" WHERE {column} = {plan.code}"
        )
    connection = sqlite3.connect(file)
    try:
        connection.execute(sql)
        connection.commit()
    finally:
        connection.close()


def results(
    source: sqlite.Sqlite, statements: Mapping[str, str]
) -> dict[str, str | None]:
    """Runs statements and digests what each returns.

    Args:
        source: The database.
        statements: Each item's SQL, by name.

    Returns:
        Each item's result digest, or None when it failed.
    """
    found: dict[str, str | None] = {}
    for name, sql in statements.items():
        try:
            found[name] = gold.run(source, sql)[1]
        except errors.Error:
            found[name] = None
    return found


def definitions(shelf: shelves.Shelf) -> dict[str, str]:
    """Lists the computation SQL of every definition on a shelf.

    Args:
        shelf: The shelf.

    Returns:
        Each definition's SQL, by concept ID.
    """
    found = {}
    for path, concept in shelf.concepts.items():
        sql = definition.statement(concept, definition.COMPUTATION, shelf.root)
        if sql is not None:
            found[path] = sql
    return found


def flag(
    copy: pathlib.Path,
    shelf: shelves.Shelf,
    questions: Mapping[str, str],
) -> tuple[set[str], list[str]]:
    """Asks watch what a changed copy reaches.

    Args:
        copy: The changed copy, under the original's file name.
        shelf: The bundle built from the original.
        questions: Each question's gold SQL, by id.

    Returns:
        The definitions and questions impact flags, and the kinds of
        change the survey found.
    """
    source = sqlite.Sqlite(copy.stem, copy)
    concepts = list(shelf.concepts.values())
    keeper = watcher.Watcher(
        [source], bundles.Bundle(shelf.root), shelves.moment
    )
    found = keeper.survey(source, concepts, shelves.MOMENT, None)
    flagged: set[str] = set()
    for change in found.changes:
        effect = impact.dependents(
            change,
            concepts,
            list(questions.items()),
            shelf.root,
            source.dialect,
        )
        flagged.update(effect.concepts)
        flagged.update(effect.questions)
    return flagged, [change.kind.value for change in found.changes]


def alter(
    file: pathlib.Path, folder: pathlib.Path, candidates: Sequence[Plan]
) -> tuple[Plan, pathlib.Path] | None:
    """Makes the first change SQLite accepts to a fresh copy.

    Args:
        file: The original database file; it is only read.
        folder: The folder for the copy; emptied for each attempt.
        candidates: The changes to try, best first.

    Returns:
        The change made and the changed copy, or None when SQLite
        refused every one.
    """
    for plan in candidates:
        copy = haystack.copy(file, folder)
        try:
            apply(copy, plan)
        except sqlite3.Error:
            continue
        return plan, copy
    return None


def replay(
    file: pathlib.Path,
    folder: pathlib.Path,
    kind: str,
    golds: Sequence[gold.Gold],
    shelf: shelves.Shelf,
) -> Outcome | None:
    """Changes a copy of a database and compares watch with the truth.

    Args:
        file: The original database file; it is only read.
        folder: An empty folder for the copy.
        kind: "rename", "drop" or "remap".
        golds: The sound gold questions of the database.
        shelf: The bundle built from the original, with its
            definitions.

    Returns:
        The outcome, or None when no change of the kind applies.

    Raises:
        groundwork.core.errors.Invalid: The kind is unknown.
    """
    original = sqlite.Sqlite(file.stem, file)
    keys = [
        f"{asset.name}.{column.name}"
        for asset in original.survey()
        for column in asset.columns
        if column.key
    ]
    made = alter(file, folder, plans(kind, golds, keys, original.dialect))
    if made is None:
        return None
    plan, copy = made
    questions = {settled.record.name: settled.record.sql for settled in golds}
    computed = definitions(shelf)
    before: dict[str, str | None] = {
        settled.record.name: settled.digest for settled in golds
    }
    before.update(results(original, computed))
    ran = {name for name, digest in before.items() if digest}
    after = results(
        sqlite.Sqlite(copy.stem, copy),
        {**questions, **computed},
    )
    flagged, changes = flag(copy, shelf, questions)
    target = f"{plan.table}.{plan.column}"
    return Outcome(
        kind=kind,
        target=f"{target} = {plan.code}" if plan.code else target,
        total=len(ran),
        truth=tuple(
            sorted(name for name in ran if after[name] != before[name])
        ),
        flagged=tuple(sorted(flagged & ran)),
        changes=tuple(sorted(set(changes))),
    )
