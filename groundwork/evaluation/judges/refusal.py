# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Refusal: the judge of abstention.

Declining is a correct outcome when the data cannot answer. A question
that expects a refusal passes only when the system declined; every
other question passes only when it did not, so the system cannot game
abstention accuracy by refusing everything.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import refusal
    >>> question = values.Question(
    ...     name="q", text="PAT for X", family="math", judge="refusal",
    ...     gold=values.Gold(kind="outcome", value=None))
    >>> trial = values.Trial(question=question, arm="full")
    >>> answer = values.Answer(text="Not available.", refused=True)
    >>> refusal.Refusal().rule(trial, answer).reason
    'declined an answerable question'
"""

from groundwork.core import values


class Refusal:
    """Rules that the system declines exactly when it should.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "refusal"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer declined as the question expects.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict.
        """
        wanted = trial.question.expect == values.Expectation.REFUSED
        passed = answer.refused == wanted
        if wanted:
            reason = "declined" if passed else "answered an unanswerable"
        else:
            reason = "answered" if passed else "declined an answerable"
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=passed,
            reason=f"{reason} question",
            answer=answer,
        )
