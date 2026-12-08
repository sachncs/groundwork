# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Shelves: the bundles a bridge evaluation retrieves from.

Each arm is a way of building a bundle from one database. The table
arm builds what the builder always builds: one concept per table,
with the data dictionary's descriptions and the joins its keys
prove. The bridge arm builds the same and turns on the two discovery
steps, so definitions are mined from the past questions it is handed
and proposed from the data dictionary. The harness arm retrieves
from the very bundle the bridge arm builds, by retrieval's own loop
of steps instead of one search. Its lookup of the values each column
holds is read from the database file alone, once per file, and only
when an arm that runs the loop first asks for the shelf: the table
and bridge arms never pay for it.

No model writes anything. The drafter's writer is Blank, which
writes empty text, so every description is the database's own and
no tag is invented; the clock is fixed, so a rebuild writes the same
files.

A build asked to sketch also records a sketch of every column's
values in each table's concept, so a replay can see a column
redefined; sketching reads every value, so only the builds that need
it do.

A build sees the database file and the past questions it is handed,
and nothing else: never a held-out question. Shelves builds each
distinct pair of database and past questions once, by the hash of
both, so the many builds an ablation asks for that share a history
are built a single time, and the builds of one database file share
the dictionary's proposals and each unit's traced lineage (see
builder.Memo), which no history changes. A run done with a bundle may
let it go,
its folder removed, so a long run over large databases holds only
the bundles it still needs.

Typical use:

    shelves = shelves.Shelves(folder)
    shelf = shelves.shelf(file, "bridge", corpus.history("shop"))
    hits = shelf.search.find("active customers", limit=5)

For example:

    >>> from groundwork.evaluation.bridge import shelves
    >>> shelves.Blank().write("Describe the table.")
    '{"description": "", "tags": [], "columns": []}'
"""

import dataclasses
import datetime
import hashlib
import json
import pathlib
import shutil
from collections.abc import Mapping, Sequence

from groundwork.build import builder
from groundwork.build import drafts
from groundwork.build import joins
from groundwork.build import mining
from groundwork.bundle import bundle as bundles
from groundwork.bundle import validation
from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.bridge import corpus
from groundwork.retrieval import harness as loops
from groundwork.retrieval import lookup as lookups
from groundwork.retrieval import search
from groundwork.sources import sqlite

TABLE = "table"
BRIDGE = "bridge"
HARNESS = "harness"
ARMS = (TABLE, BRIDGE, HARNESS)
MINES = (BRIDGE, HARNESS)
PRODUCER = "groundwork"
EMPTY = json.dumps({"description": "", "tags": [], "columns": []})
MOMENT = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
LENGTH = 16


class Blank:
    """A writer that writes nothing, so no model drafts any text.

    Attributes:
        name: The writer's name in generated events.
    """

    name = "none"

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Writes an empty draft whatever is asked.

        Args:
            prompt: Ignored.
            schema: Ignored.

        Returns:
            A JSON object with an empty description, no tags and no
            column notes.
        """
        del prompt, schema
        return EMPTY


def moment() -> datetime.datetime:
    """Reads the fixed clock every evaluation build runs on.

    Returns:
        The same moment, always.
    """
    return MOMENT


@dataclasses.dataclass(frozen=True, slots=True)
class Shelf:
    """One built bundle, ready to retrieve from.

    Attributes:
        root: The bundle's folder.
        concepts: Every concept in it, by concept ID.
        catalog: The column names of each table of its database.
        search: The search over its concepts.
        failures: What the build reported failing, for people.
        dialect: The SQL dialect of its database.
        assets: The tables of its database, as a survey reads them.
        harness: Retrieval's loop of steps over the bundle; None
            until an arm that runs it asks for the shelf.
    """

    root: pathlib.Path
    concepts: Mapping[str, values.Concept]
    catalog: Mapping[str, tuple[str, ...]]
    search: search.Search
    failures: tuple[str, ...] = ()
    dialect: str = sqlite.DIALECT
    assets: tuple[values.Asset, ...] = ()
    harness: loops.Harness | None = None


def entries(records: Sequence[corpus.Record]) -> tuple[mining.Entry, ...]:
    """Turns past questions into what mining reads.

    Args:
        records: The past questions.

    Returns:
        Each one's question, SQL and evidence.
    """
    return tuple(
        mining.Entry(record.question, record.sql, record.evidence)
        for record in records
    )


def key(
    file: pathlib.Path,
    arm: str,
    records: Sequence[corpus.Record],
    sketch: bool = False,
) -> str:
    """Names one build by everything it reads.

    Args:
        file: The database file.
        arm: The arm.
        records: The past questions it is handed; the table arm
            reads none, so they do not count for it.
        sketch: Whether it sketches the columns' values.

    Returns:
        The hexadecimal SHA-256 of the file's path, size and time of
        change, the arm and the past questions, and of the sketching
        when it sketches.
    """
    status = file.stat()
    read = records if arm in MINES else ()
    content = [
        str(file.resolve()),
        status.st_size,
        status.st_mtime_ns,
        arm,
        [
            [record.name, record.question, record.sql, record.evidence]
            for record in read
        ],
    ] + (["sketch"] if sketch else [])
    text = json.dumps(content, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build(
    file: pathlib.Path,
    arm: str,
    records: Sequence[corpus.Record],
    root: pathlib.Path,
    sketch: bool = False,
    memo: builder.Memo | None = None,
) -> Shelf:
    """Builds one arm's bundle from one database.

    Args:
        file: The database file; its name without the suffix is the
            source's name.
        arm: "table", or "bridge" or "harness", which build alike.
        records: The past questions the bridge arm mines; ignored by
            the table arm.
        root: An empty folder to write the bundle in.
        sketch: True to record a sketch of every column's values.
        memo: What the builds of this database file share; None to
            work everything out afresh.

    Returns:
        The shelf, with no harness.

    Raises:
        groundwork.core.errors.Invalid: The file is not a database.
    """
    source = sqlite.Sqlite(file.stem, file)
    past = entries(records)
    steps = {}
    if arm in MINES:
        steps[source.name] = builder.Steps(
            past=(lambda: past) if past else None,
            dictionary=True,
            sketch=sketch,
            memo=memo,
        )
    elif sketch:
        steps[source.name] = builder.Steps(sketch=True)
    shelf = bundles.Bundle(root)
    made = builder.Builder(
        [source],
        drafts.Drafter(Blank(), PRODUCER, moment),
        joins.Joiner,
        shelf,
        validation.validate,
        steps,
    )
    report = made.build(None, MOMENT)
    concepts = {concept.path: concept for concept in shelf.load()}
    assets = tuple(source.survey())
    engine = search.Search(concepts.values(), moment)
    return Shelf(
        root=root,
        concepts=concepts,
        catalog={
            name: tuple(columns)
            for name, columns in builder.catalog(assets).items()
        },
        assets=assets,
        search=engine,
        failures=tuple(
            f"{failure.step} {failure.asset}: {failure.message}"
            for failure in report.failures
        ),
    )


def looped(shelf: Shelf, lookup: lookups.Lookup) -> Shelf:
    """Readies retrieval's loop of steps over a built shelf.

    Args:
        shelf: The shelf.
        lookup: The values its database's columns hold.

    Returns:
        The same shelf, with its harness.
    """
    loop = loops.Harness(
        shelf.concepts.values(), shelf.assets, lookup, shelf.search
    )
    return dataclasses.replace(shelf, harness=loop)


class Shelves:
    """Builds each distinct bundle once, in a working folder.

    Attributes:
        folder: Where the bundles are written, one folder each.
        built: Each built shelf still held, by the hash of what it
            read.
        lookups: The values each database's columns hold, read once
            per database file.
        failures: What every build reported failing, for people,
            kept when its shelf is let go.
        memos: What the builds of each database file share, by file.
    """

    def __init__(self, folder: pathlib.Path) -> None:
        """Binds the shelves to a working folder.

        Args:
            folder: Where the bundles are written.
        """
        self.folder = folder
        self.built: dict[str, Shelf] = {}
        self.lookups: dict[pathlib.Path, lookups.Lookup] = {}
        self.failures: set[str] = set()
        self.memos: dict[pathlib.Path, builder.Memo] = {}

    def shelf(
        self,
        file: pathlib.Path,
        arm: str,
        records: Sequence[corpus.Record] = (),
        sketch: bool = False,
    ) -> Shelf:
        """Builds one arm's bundle, or returns it when already built.

        Args:
            file: The database file.
            arm: "table", "bridge" or "harness"; the harness arm
                shares the bridge arm's shelf.
            records: The past questions the bridge arm mines.
            sketch: True to record a sketch of every column's values.

        Returns:
            The shelf; with its harness for the harness arm, whose
            lookup is read the first time any shelf of the file
            needs it.

        Raises:
            groundwork.core.errors.Invalid: The arm is unknown, the
                file is not a database, or a record handed in is not
                history: a held-out question never reaches a build.
        """
        if arm not in ARMS:
            raise errors.Invalid(f"arm {arm!r} is not one of {ARMS}")
        for record in records:
            if record.split != corpus.HISTORY:
                raise errors.Invalid(
                    f"question {record.name} is held out, not history"
                )
        built = BRIDGE if arm in MINES else arm
        name = key(file, built, records, sketch)
        if name not in self.built:
            root = self.folder / name[:LENGTH]
            if root.exists():
                shutil.rmtree(root)
            root.mkdir(parents=True)
            memo = self.memos.setdefault(file, builder.Memo())
            self.built[name] = build(file, built, records, root, sketch, memo)
            self.failures.update(self.built[name].failures)
        if arm == HARNESS and self.built[name].harness is None:
            self.built[name] = looped(self.built[name], self.lookup(file))
        return self.built[name]

    def drop(
        self,
        file: pathlib.Path,
        records: Sequence[corpus.Record],
        sketch: bool = False,
    ) -> None:
        """Lets go of the bundle the mining arms built from a history.

        Its folder is removed; asked for again, it is built again.
        What its build reported failing is kept.

        Args:
            file: The database file.
            records: The past questions it was built from.
            sketch: Whether it sketched the columns' values.
        """
        name = key(file, BRIDGE, records, sketch)
        if self.built.pop(name, None) is not None:
            shutil.rmtree(self.folder / name[:LENGTH], ignore_errors=True)

    def reported(self) -> tuple[str, ...]:
        """Lists what any build reported failing, across the run.

        Returns:
            Each failure once, sorted.
        """
        return tuple(sorted(self.failures))

    def skipped(self) -> tuple[str, ...]:
        """Lists the columns no lookup could read, across the run.

        Returns:
            Each as "<database> <table>.<column>: <reason>", sorted.
        """
        return tuple(
            sorted(
                f"{file.stem} {column}: {reason}"
                for file, lookup in self.lookups.items()
                for column, reason in lookup.skipped.items()
            )
        )

    def lookup(self, file: pathlib.Path) -> lookups.Lookup:
        """Reads the values a database's columns hold, once per file.

        Args:
            file: The database file.

        Returns:
            Its lookup: the data dictionary's listed values and a
            sample of each text column's distinct values.
        """
        if file not in self.lookups:
            source = sqlite.Sqlite(file.stem, file)
            self.lookups[file] = lookups.Lookup.sample(source, source.survey())
        return self.lookups[file]
