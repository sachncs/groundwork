# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Triage: a model's explanation of a failure, as evidence for people.

classify names why a development trial failed, deterministically, and
that class is the one evolve reports. A triage writer may add a short
explanation that names the tool call that went wrong, citing it by
its number in the answer's trajectory. The writer is never told the
deterministic class, so its own reading is independent.

Code checks the explanation and never acts on it:

* the writer's stated class is compared with the deterministic one;
  when they differ the note is flagged "disagree" for a person, and
  the deterministic class stays the one reported;
* the cited call must exist among the answer's receipts or concepts;
  otherwise the citation is flagged "invalid".

Calls are numbered from one: first each receipt, in order, then each
concept consulted.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evolve import classify, triage
    >>> class Writer:
    ...     name = "gemini-x"
    ...     def write(self, prompt, schema=None):
    ...         return ('{"cause": "join", "call": 3,'
    ...                 ' "explanation": "Joined on the wrong key."}')
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="number",
    ...     gold=values.Gold(kind="number", value=1))
    >>> verdict = values.Verdict(values.Trial(question, "full"),
    ...                          "number", False)
    >>> answer = values.Answer("2", concepts=("sales/orders",))
    >>> note = triage.Triage(Writer()).explain(
    ...     verdict, answer, classify.Class.METRIC)
    >>> note.flags()
    ('disagree', 'invalid')
"""

import dataclasses
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation.agents import reply
from groundwork.evolve import classify

DISAGREE = "disagree"
INVALID = "invalid"
SCHEMA = {
    "type": "object",
    "properties": {
        "cause": {
            "type": "string",
            "enum": [cause.value for cause in classify.Class],
        },
        "call": {"type": "integer"},
        "explanation": {"type": "string"},
    },
    "required": ["cause", "explanation"],
}
CLASSES = """\
retrieval: search never returned a table the answer needed
ranking: search returned the table, but the agent did not use it
join: the right tables were joined on the wrong keys
metric: the right tables and join, but a wrong computation
coverage: the answer needs a source that is not configured
agent: the agent errored or timed out"""
PROMPT = """\
An agent answered a question with the tool calls listed below, and
its answer was judged wrong. In two sentences at most, explain which
tool call went wrong and how. Cite that call by its number.

Question: {question}
Judged: {reason}
Answer: {answer}

Tool calls:
{calls}

Name the one cause that fits best:
{classes}

Answer as JSON: {{"cause": "...", "call": 1, "explanation": "..."}}
"""


@dataclasses.dataclass(frozen=True, slots=True)
class Note:
    """A writer's explanation of one failure, checked by code.

    Attributes:
        text: The explanation, for people only.
        stated: The class the writer named, as written.
        call: The call number the writer cited, if any.
        valid: True when the cited call exists in the answer.
        agrees: True when the stated class is the deterministic one.
    """

    text: str
    stated: str
    call: int | None
    valid: bool
    agrees: bool

    def flags(self) -> tuple[str, ...]:
        """Names what a person should look at.

        Returns:
            "disagree" when the classes differ and "invalid" when the
            citation names no call, in that order.
        """
        found = () if self.agrees else (DISAGREE,)
        return found + (() if self.valid else (INVALID,))


def calls(answer: values.Answer | None) -> list[str]:
    """Lists the tool calls of an answer's trajectory, numbered.

    Args:
        answer: The answer, or None when the agent gave none.

    Returns:
        One line per call, receipts first, then concepts.
    """
    if answer is None:
        return []
    lines = [
        f"query on {receipt.source}: {receipt.statement}"
        f" ({len(receipt.rows)} rows)"
        for receipt in answer.receipts
    ]
    lines += [f"concept {path}" for path in answer.concepts]
    return [f"{index}. {line}" for index, line in enumerate(lines, 1)]


def cited(found: object, total: int) -> tuple[int | None, bool]:
    """Reads a cited call number and checks that the call exists.

    Args:
        found: The "call" value of the reply.
        total: How many calls the answer made.

    Returns:
        The number, or None when none was cited, and whether it names
        one of the calls.
    """
    if isinstance(found, bool) or not isinstance(found, int):
        return None, False
    return found, 1 <= found <= total


class Triage:
    """Asks a writer why a trial failed, and checks what it says.

    Attributes:
        writer: The model that writes the explanation.
    """

    def __init__(self, writer: seams.Writer) -> None:
        """Chooses the writer.

        Args:
            writer: The model that writes the explanation.
        """
        self.writer = writer

    def explain(
        self,
        verdict: values.Verdict,
        answer: values.Answer | None,
        cause: classify.Class,
    ) -> Note:
        """Has the writer explain a failure, then checks its note.

        The writer sees the question, the verdict's reason, the
        answer and the numbered calls, but not the deterministic
        class. A failed call or a malformed reply becomes a note that
        disagrees and cites nothing, so it is flagged for a person.

        Args:
            verdict: The failing verdict.
            answer: The answer the arm gave, or None when the agent
                errored or timed out.
            cause: The class classify gave, which stays the one
                reported.

        Returns:
            The writer's note with code's checks.
        """
        listed = calls(answer)
        prompt = PROMPT.format(
            question=verdict.trial.question.text,
            reason=verdict.reason or "-",
            answer=answer.text if answer is not None else "(no answer)",
            calls="\n".join(listed) or "(none)",
            classes=CLASSES,
        )
        try:
            text = self.writer.write(prompt, SCHEMA)
        except errors.Error as error:
            return Note(f"no explanation: {error}", "", None, False, False)
        try:
            found = reply.read(text)
        except errors.Invalid:
            return Note(" ".join(text.split()), "", None, False, False)
        stated = str(found.get("cause", "")).strip().lower()
        call, valid = cited(found.get("call"), len(listed))
        return Note(
            text=" ".join(str(found.get("explanation", "")).split()),
            stated=stated,
            call=call,
            valid=valid,
            agrees=stated == cause.value,
        )


def explanations(notes: Sequence[Note]) -> dict[str, int]:
    """Counts the notes flagged for each reason.

    Args:
        notes: The notes.

    Returns:
        How many notes carry each flag, by flag.
    """
    found = {DISAGREE: 0, INVALID: 0}
    for note in notes:
        for flag in note.flags():
            found[flag] += 1
    return found
