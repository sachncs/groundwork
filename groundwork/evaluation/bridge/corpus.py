# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Corpus: the databases and questions a bridge evaluation reads.

A corpus is a folder laid out like this:

    databases/<database>/<database>.sqlite
    databases/<database>/descriptions/<table>.csv
    questions.jsonl
    mappings.jsonl

Each line of questions.jsonl is one JSON object with the keys id,
database, question, sql, evidence and split, and optionally
difficulty. A question whose split is "history" stands for the
database's past queries: its SQL is query history and its evidence
documented knowledge. A question whose split is "test" is held out.
The data dictionary and mappings.jsonl may be absent; each line of
the latter names a concept, its database, the columns it maps to and
its expression.

The corpus hands out history in full, but a held-out question only
by its words: asked never keeps its SQL or evidence. Only the scorer
reveals them, through record, once the bundles are decided.

Typical use:

    corpus = corpora.Corpus(pathlib.Path("suite"))
    for database in corpus.databases():
        past = corpus.history(database)
        asked = corpus.asked(database)

For example:

    >>> from groundwork.evaluation.bridge import corpus
    >>> entry = {"id": 7, "database": "shop", "question": "How many?",
    ...          "sql": "SELECT 1", "evidence": "", "split": "test"}
    >>> corpus.record(entry, "line 1", reveal=False).sql
    ''
    >>> corpus.record(entry, "line 1", reveal=True).name
    '7'
"""

import dataclasses
import json
import pathlib
from collections.abc import Iterator, Mapping

from groundwork.core import errors

HISTORY = "history"
TEST = "test"
SPLITS = (HISTORY, TEST)
FOLDER = "databases"
QUESTIONS = "questions.jsonl"
MAPPINGS = "mappings.jsonl"
SUFFIX = ".sqlite"


@dataclasses.dataclass(frozen=True, slots=True)
class Record:
    """One question of a corpus.

    Attributes:
        name: The question's id, as text.
        database: The database it is about.
        question: The words of the question.
        split: "history" or "test".
        sql: The SQL that answers it; empty for a held-out question
            that has not been revealed.
        evidence: The documented knowledge the answer relies on;
            empty when there is none or it has not been revealed.
        difficulty: The corpus's difficulty label, or "unknown".
    """

    name: str
    database: str
    question: str
    split: str = HISTORY
    sql: str = ""
    evidence: str = ""
    difficulty: str = "unknown"


@dataclasses.dataclass(frozen=True, slots=True)
class Bridge:
    """One gold mapping from a business concept to its columns.

    Attributes:
        concept: The concept's words, such as "active customers".
        database: The database it is about.
        columns: The qualified columns it maps to, "<table>.<column>".
        expression: The SQL expression it stands for, possibly empty.
    """

    concept: str
    database: str
    columns: tuple[str, ...] = ()
    expression: str = ""


def lines(file: pathlib.Path) -> Iterator[tuple[str, dict[str, object]]]:
    """Reads a file of JSON objects, one per line.

    Args:
        file: The file.

    Yields:
        Each object with where it was read, as "<file>:<line>".
        Blank lines are skipped.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read or a
            line is not a JSON object.
    """
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as failure:
        raise errors.Invalid(f"{file}: {failure}") from failure
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        where = f"{file}:{number}"
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as failure:
            raise errors.Invalid(f"{where}: {failure.msg}") from None
        if not isinstance(entry, dict):
            raise errors.Invalid(f"{where}: not a JSON object")
        yield where, entry


def field(entry: Mapping[str, object], key: str) -> str:
    """Reads one field of a line as text.

    Args:
        entry: The parsed line.
        key: The field's name.

    Returns:
        The field as text: a number is written out, and a missing or
        null field is "".
    """
    value = entry.get(key)
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value)


def record(entry: Mapping[str, object], where: str, reveal: bool) -> Record:
    """Reads one question line.

    Args:
        entry: The parsed line.
        where: Where it was read, for errors.
        reveal: True to keep the SQL and evidence; False keeps only
            the question's words.

    Returns:
        The question.

    Raises:
        groundwork.core.errors.Invalid: The line has no id, database
            or SQL, or a split other than "history" or "test".
    """
    split = field(entry, "split")
    if split not in SPLITS:
        raise errors.Invalid(
            f"{where}: split {split!r} is not history or test"
        )
    name, database = field(entry, "id"), field(entry, "database")
    if not name or not database or not field(entry, "sql"):
        raise errors.Invalid(f"{where}: needs an id, a database and sql")
    return Record(
        name=name,
        database=database,
        question=field(entry, "question"),
        split=split,
        sql=field(entry, "sql") if reveal else "",
        evidence=field(entry, "evidence") if reveal else "",
        difficulty=field(entry, "difficulty") or "unknown",
    )


class Corpus:
    """A folder of databases with their past and held-out questions.

    Attributes:
        root: The corpus folder.
    """

    def __init__(self, root: pathlib.Path) -> None:
        """Binds the corpus to its folder.

        Args:
            root: The corpus folder.

        Raises:
            groundwork.core.errors.Invalid: The folder has no
                databases folder or no questions file.
        """
        self.root = root
        if not (root / FOLDER).is_dir() or not (root / QUESTIONS).is_file():
            raise errors.Invalid(
                f"{root} needs {FOLDER}/ and {QUESTIONS} to be a corpus"
            )

    def databases(self) -> tuple[str, ...]:
        """Lists the databases the corpus holds.

        Returns:
            The name of every folder under databases/ that holds a
            file of the same name, sorted.
        """
        return tuple(
            sorted(
                folder.name
                for folder in (self.root / FOLDER).iterdir()
                if (folder / (folder.name + SUFFIX)).is_file()
            )
        )

    def file(self, database: str) -> pathlib.Path:
        """Finds one database's file.

        Args:
            database: The database's name.

        Returns:
            The path of its SQLite file.

        Raises:
            groundwork.core.errors.Invalid: The corpus has no such
                database.
        """
        file = self.root / FOLDER / database / (database + SUFFIX)
        if not file.is_file():
            raise errors.Invalid(f"the corpus has no database {database!r}")
        return file

    def questions(self, database: str, split: str) -> list[Record]:
        """Reads one database's questions of one split, unrevealed.

        Args:
            database: The database's name.
            split: "history" or "test".

        Returns:
            The questions, in file order, with their SQL kept only
            for history.

        Raises:
            groundwork.core.errors.Invalid: The questions file is
                malformed.
        """
        found = []
        for where, entry in lines(self.root / QUESTIONS):
            read = record(entry, where, reveal=False)
            if read.database != database or read.split != split:
                continue
            if split == HISTORY:
                read = record(entry, where, reveal=True)
            found.append(read)
        return found

    def history(self, database: str) -> tuple[Record, ...]:
        """Reads one database's past questions, with their SQL.

        Args:
            database: The database's name.

        Returns:
            The history, in file order.

        Raises:
            groundwork.core.errors.Invalid: The questions file is
                malformed.
        """
        return tuple(self.questions(database, HISTORY))

    def asked(self, database: str) -> tuple[Record, ...]:
        """Reads one database's held-out questions, by their words only.

        Args:
            database: The database's name.

        Returns:
            The held-out questions, in file order, each with empty
            SQL and evidence.

        Raises:
            groundwork.core.errors.Invalid: The questions file is
                malformed.
        """
        return tuple(self.questions(database, TEST))

    def bridges(self, database: str) -> tuple[Bridge, ...]:
        """Reads one database's gold mappings, when the corpus has any.

        Args:
            database: The database's name.

        Returns:
            The mappings, in file order; none without mappings.jsonl.

        Raises:
            groundwork.core.errors.Invalid: The mappings file is
                malformed.
        """
        file = self.root / MAPPINGS
        if not file.is_file():
            return ()
        found = []
        for where, entry in lines(file):
            columns = entry.get("columns")
            concept = field(entry, "concept")
            if not concept or not isinstance(columns, list):
                raise errors.Invalid(f"{where}: needs a concept and columns")
            if field(entry, "database") != database:
                continue
            found.append(
                Bridge(
                    concept=concept,
                    database=database,
                    columns=tuple(str(column) for column in columns),
                    expression=field(entry, "expression"),
                )
            )
        return tuple(found)
