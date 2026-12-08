# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Ranking: the judge of ordered and top-N answers.

The gold lists members in order. The answer passes when its first
members, as many as the gold lists, are the gold members in the gold
order. Members are read and compared as the sets judge does.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import ranking
    >>> question = values.Question(
    ...     name="q", text="Top two regions", family="ranking",
    ...     judge="ranking",
    ...     gold=values.Gold(kind="ranking", value=["north", "south"]))
    >>> trial = values.Trial(question=question, arm="full")
    >>> answer = values.Answer(text="North, South, East")
    >>> ranking.Ranking().rule(trial, answer).passed
    True
"""

from groundwork.core import values
from groundwork.evaluation.judges import sets


class Ranking:
    """Rules on questions whose gold is an ordered list.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "ranking"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer leads with the gold order.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, showing both orders when it fails.

        Raises:
            groundwork.core.errors.Invalid: The gold is not a list.
        """
        gold = sets.expected(trial.question.gold)
        found = sets.members(answer)[: len(gold)]
        passed = found == gold
        reason = (
            "the order matches"
            if passed
            else f"expected {list(gold)}, found {list(found)}"
        )
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=passed,
            reason=reason,
            answer=answer,
        )
