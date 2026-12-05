# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Context: what each arm shows a model before it writes its SQL.

Every arm shows the same schema: each table's columns, types,
primary key and declared foreign keys, written as CREATE TABLE
statements, with no description. What follows the schema is the
arm's own notes, and every arm's notes share one budget of
whitespace tokens, taken in rank order and stopping at the first
note that would not fit, so no arm wins by showing more. The default,
2000, holds the concept of a table with a hundred described columns;
at 1000 such a concept never fits, and both retrieving arms would
show nothing for the questions that need it most:

* "table": the concepts retrieved for the question from the bundle
  of one concept per table, with the data dictionary's words;
* "bridge": the concepts retrieved from the bundle that also holds
  definitions, mined from history or proposed from the dictionary;
* "evidence": the suite's own hint for the question. This is a
  ceiling, there only to show how far a perfect hint would go; the
  product never has it;
* "bare": nothing; the schema alone.

A concept is shown by its body, the text a reader sees: its title,
description, columns or SQL, and the questions it answers.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.bridge import context
    >>> orders = values.Asset(
    ...     source="shop", name="orders", kind="table",
    ...     columns=(values.Column("id", "INTEGER", key=True),
    ...              values.Column("order date", "TEXT")))
    >>> print(context.schema([orders]))
    CREATE TABLE orders (
      id INTEGER,
      "order date" TEXT,
      PRIMARY KEY (id)
    );
    >>> context.fill(["one two", "three four five", "six"], 4)
    ['one two']
"""

import dataclasses
import re
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import values
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves
from groundwork.sources import sqlite

TABLE = shelves.TABLE
BRIDGE = shelves.BRIDGE
EVIDENCE = "evidence"
BARE = "bare"
ARMS = (TABLE, BRIDGE, EVIDENCE, BARE)
CEILING = EVIDENCE
BUDGET = 2000
PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
INSTRUCTION = (
    "You write one SQLite query that answers a question about a"
    " database. Use only the tables and columns in the schema."
)
REQUEST = (
    "Reply with the SQLite query only, in one ```sql fenced block,"
    " with no explanation."
)


@dataclasses.dataclass(frozen=True, slots=True)
class Context:
    """What one arm shows the model for one question.

    Attributes:
        arm: The arm, one of ARMS.
        schema: The database's schema, the same for every arm.
        notes: The arm's notes, best first, within the budget.
    """

    arm: str
    schema: str
    notes: tuple[str, ...] = ()

    @property
    def spent(self) -> int:
        """The whitespace tokens the notes take of the budget."""
        return sum(size(note) for note in self.notes)

    def prompt(self, question: str) -> str:
        """Writes the prompt for one question.

        Args:
            question: The question's words.

        Returns:
            The instruction, the schema, the notes when there are
            any, the question and the request for one query.
        """
        parts = [INSTRUCTION, f"Schema:\n{self.schema}"]
        if self.notes:
            parts.append("Notes:\n" + "\n\n".join(self.notes))
        parts += [f"Question: {question}", REQUEST]
        return "\n\n".join(parts)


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


def table(asset: values.Asset) -> str:
    """Writes one table as a CREATE TABLE statement.

    Args:
        asset: The table.

    Returns:
        The statement: each column with its type, then the primary
        key and each declared foreign key.
    """
    lines = [
        f"  {name(column.name)} {column.kind}".rstrip()
        for column in asset.columns
    ]
    keys = [name(column.name) for column in asset.columns if column.key]
    if keys:
        joined = ", ".join(keys)
        lines.append(f"  PRIMARY KEY ({joined})")
    lines += [
        f"  FOREIGN KEY ({name(link.column)}) REFERENCES"
        f" {name(link.target)} ({name(link.field)})"
        for link in asset.references
    ]
    body = ",\n".join(lines)
    return f"CREATE TABLE {name(asset.name)} (\n{body}\n);"


def schema(assets: Sequence[values.Asset]) -> str:
    """Writes a database's schema.

    Args:
        assets: Its tables and views, as a survey reads them.

    Returns:
        One CREATE TABLE statement per asset, in the order given.
    """
    return "\n".join(table(asset) for asset in assets)


def size(text: str) -> int:
    """Counts a text's whitespace tokens.

    Args:
        text: The text.

    Returns:
        How many whitespace-separated tokens it holds.
    """
    return len(text.split())


def fill(notes: Sequence[str], budget: int) -> list[str]:
    """Takes notes in rank order while they fit in a token budget.

    Args:
        notes: The notes, best first.
        budget: The most whitespace tokens they may take together.

    Returns:
        The leading notes that fit together; it stops at the first
        that would not, so no lesser note is picked over a better.
    """
    taken = []
    spent = 0
    for note in notes:
        spent += size(note)
        if spent > budget:
            break
        taken.append(note)
    return taken


def retrieved(question: str, shelf: shelves.Shelf) -> list[str]:
    """Shows the concepts a bundle retrieves for a question.

    Args:
        question: The question's words.
        shelf: The bundle to retrieve from.

    Returns:
        Each retrieved concept's body, best first.
    """
    return [
        concept.body.strip()
        for concept in scoring.rank(question, shelf)
        if concept.body.strip()
    ]


def gather(
    arm: str,
    question: str,
    text: str,
    shelf: shelves.Shelf | None = None,
    evidence: str = "",
    budget: int = BUDGET,
) -> Context:
    """Gathers what one arm shows the model for one question.

    Args:
        arm: The arm, one of ARMS.
        question: The question's words.
        text: The database's schema, as schema writes it.
        shelf: The bundle the table and bridge arms retrieve from.
        evidence: The suite's hint, which only the evidence arm
            shows.
        budget: The most whitespace tokens the notes may take.

    Returns:
        The context.

    Raises:
        groundwork.core.errors.Invalid: The arm is unknown, or a
            retrieving arm has no bundle.
    """
    if arm not in ARMS:
        raise errors.Invalid(f"arm {arm!r} is not one of {ARMS}")
    notes: list[str] = []
    if arm in (TABLE, BRIDGE):
        if shelf is None:
            raise errors.Invalid(f"the {arm} arm needs a bundle")
        notes = retrieved(question, shelf)
    elif arm == EVIDENCE and evidence.strip():
        notes = [evidence.strip()]
    return Context(arm, text, tuple(fill(notes, budget)))
