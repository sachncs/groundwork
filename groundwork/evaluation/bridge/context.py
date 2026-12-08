# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Context: what each arm shows a model before it writes its SQL.

Every arm shows a schema, written as CREATE TABLE statements with no
description, and then its own notes. How much schema is shown is set
once for every arm (see outline): under "full" each arm shows the
whole schema for free and only the notes share the budget; under
"found" each arm shows only the tables and columns its own notes
reached, and that schema counts against the same budget as the
notes, so no arm wins by showing more. Every arm's notes share one
budget of whitespace tokens. Every retrieving arm fills it the same
way (see retrieval.budget): the notes that cover the most per token,
a note too large skipped and the fill going on, a table shown as a
brief of its columns when its body does not fit, and a definition
with a line on each table it reads:

* "table": the concepts retrieved for the question from the bundle
  of one concept per table, with the data dictionary's words;
* "bridge": the concepts retrieved from the bundle that also holds
  definitions, mined from history or proposed from the dictionary;
* "harness": the notes retrieval's own loop of steps gathers from
  the bridge arm's bundle: search, the columns that hold the values
  the question names, the links of the best concepts and the join
  path between the best tables, filled into the same budget;
* "evidence": the suite's own hint for the question. This is a
  ceiling, there only to show how far a perfect hint would go; the
  product never has it;
* "bare": nothing; the schema alone.

The evidence and bare arms retrieve nothing, so under "found" they
reach no table and show no schema: the whole schema is theirs only
under "full".

A concept is shown in the largest of its forms that the budget
allows (see retrieval.notes): its full body, the text a reader of the
bundle sees, or a brief of it.

For example:

    >>> from groundwork.evaluation.bridge import context
    >>> shown = context.Context("bare", "CREATE TABLE t (a INTEGER);")
    >>> shown.spent
    0
    >>> counted = context.Context("bare", "CREATE TABLE t (a INTEGER);",
    ...                           counted=True)
    >>> counted.spent
    5
"""

import dataclasses

from groundwork.core import errors
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves

TABLE = shelves.TABLE
BRIDGE = shelves.BRIDGE
HARNESS = shelves.HARNESS
EVIDENCE = "evidence"
BARE = "bare"
ARMS = (TABLE, BRIDGE, HARNESS, EVIDENCE, BARE)
CEILING = EVIDENCE
BUDGET = 2000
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
        schema: The schema it shows: the whole database's, the same
            for every arm, or only what its notes reached.
        notes: The arm's notes, best first, within the budget.
        counted: True when the schema counts against the budget.
    """

    arm: str
    schema: str
    notes: tuple[str, ...] = ()
    counted: bool = False

    @property
    def spent(self) -> int:
        """The whitespace tokens charged to the budget."""
        taken = sum(size(note) for note in self.notes)
        return taken + (size(self.schema) if self.counted else 0)

    def prompt(self, question: str) -> str:
        """Writes the prompt for one question.

        Args:
            question: The question's words.

        Returns:
            The instruction, the schema and the notes when there are
            any, the question and the request for one query.
        """
        parts = [INSTRUCTION]
        if self.schema:
            parts.append(f"Schema:\n{self.schema}")
        if self.notes:
            parts.append("Notes:\n" + "\n\n".join(self.notes))
        parts += [f"Question: {question}", REQUEST]
        return "\n\n".join(parts)


def size(text: str) -> int:
    """Counts a text's whitespace tokens.

    Args:
        text: The text.

    Returns:
        How many whitespace-separated tokens it holds.
    """
    return len(text.split())


def retrieved(
    arm: str, question: str, shelf: shelves.Shelf, budget: int
) -> list[str]:
    """Shows the notes a bundle retrieves for a question.

    Args:
        arm: The retrieving arm.
        question: The question's words.
        shelf: The bundle to retrieve from.
        budget: The most whitespace tokens the notes may take.

    Returns:
        Each note's text, in the order the fill took them.
    """
    return [note.text for note in scoring.show(question, shelf, arm, budget)]


def gather(
    arm: str,
    question: str,
    text: str,
    shelf: shelves.Shelf | None = None,
    evidence: str = "",
    budget: int = BUDGET,
) -> Context:
    """Gathers what one arm shows the model, with the whole schema.

    Args:
        arm: The arm, one of ARMS.
        question: The question's words.
        text: The database's schema, as outline.schema writes it.
        shelf: The bundle the retrieving arms retrieve from.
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
    if arm in shelves.ARMS:
        if shelf is None:
            raise errors.Invalid(f"the {arm} arm needs a bundle")
        notes = retrieved(arm, question, shelf, budget)
    elif arm == EVIDENCE and 0 < size(evidence) <= budget:
        notes = [evidence.strip()]
    return Context(arm, text, tuple(notes))


def reached(
    arm: str,
    question: str,
    shelf: shelves.Shelf | None = None,
    evidence: str = "",
    budget: int = BUDGET,
) -> Context:
    """Gathers what one arm shows, with only the schema it reached.

    The notes and the schema they reach share the budget, fitted as
    scoring.framed fits them; the evidence and bare arms reach no
    table, so show no schema.

    Args:
        arm: The arm, one of ARMS.
        question: The question's words.
        shelf: The bundle the retrieving arms retrieve from.
        evidence: The suite's hint, which only the evidence arm
            shows.
        budget: The most whitespace tokens the notes and the schema
            may take together.

    Returns:
        The context, its schema counted.

    Raises:
        groundwork.core.errors.Invalid: The arm is unknown, or a
            retrieving arm has no bundle.
    """
    if arm not in ARMS:
        raise errors.Invalid(f"arm {arm!r} is not one of {ARMS}")
    if arm not in shelves.ARMS:
        shown = gather(arm, question, "", None, evidence, budget)
        return dataclasses.replace(shown, counted=True)
    if shelf is None:
        raise errors.Invalid(f"the {arm} arm needs a bundle")
    taken, drawn = scoring.framed(question, shelf, arm, budget)
    return Context(arm, drawn, tuple(note.text for note in taken), True)
