# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Sets: the judge of member lists from set operations.

Union, intersection and difference questions expect a set of members.
The answer's members are the first cell of each row of its result
receipt, or, when it made no data call, the comma, semicolon or line
separated parts of its text. Members compare without regard to case
or runs of spaces.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import sets
    >>> question = values.Question(
    ...     name="q", text="Entities in both groups", family="sets",
    ...     judge="sets",
    ...     gold=values.Gold(kind="set", value=["Acme Ltd", "Bolt"]))
    >>> trial = values.Trial(question=question, arm="full")
    >>> answer = values.Answer(text="bolt;  ACME  ltd")
    >>> sets.Sets().rule(trial, answer).passed
    True
"""

import re
from collections.abc import Iterable

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import rows

SEPARATOR = re.compile(r"[,;\n]")


def normalize(member: object) -> str:
    """Puts a member in the form members are compared in.

    Args:
        member: A member as given by the gold or the answer.

    Returns:
        The text, case folded, with runs of spaces collapsed.
    """
    return " ".join(str(member).split()).casefold()


def members(answer: values.Answer) -> tuple[str, ...]:
    """Lists the members an answer gives, in its order, normalized.

    Args:
        answer: The answer to read.

    Returns:
        The normalized members, empty parts dropped.
    """
    receipt = rows.final(answer)
    if receipt is not None:
        found = [entry[0] for entry in receipt.rows if entry]
    else:
        found = list(SEPARATOR.split(answer.text))
    return tuple(member for member in map(normalize, found) if member)


def expected(gold: values.Gold) -> tuple[str, ...]:
    """Lists the gold members, in gold order, normalized.

    Args:
        gold: The question's gold.

    Returns:
        The normalized members.

    Raises:
        groundwork.core.errors.Invalid: The gold is not a list.
    """
    value = gold.value
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes)):
        raise errors.Invalid(f"gold must list members, not {value!r}")
    return tuple(normalize(member) for member in value)


class Sets:
    """Rules on questions whose gold is a set of members.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "sets"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer's members equal the gold set.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, naming missing and extra members on failure.

        Raises:
            groundwork.core.errors.Invalid: The gold is not a list.
        """
        gold = set(expected(trial.question.gold))
        found = set(members(answer))
        absent = sorted(gold - found)
        extra = sorted(found - gold)
        reason = "the members match"
        if absent or extra:
            reason = f"missing {absent}, extra {extra}"
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=not (absent or extra),
            reason=reason,
            answer=answer,
        )
