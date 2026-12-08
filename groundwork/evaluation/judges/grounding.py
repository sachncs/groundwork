# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Grounding: the judge that no answer invents a number.

Every number an answer states must equal a number in a receipt from
the same session. Equality allows a relative 1e-9 for floating point
noise, or an absolute 0.005 for figures rounded to two places for
display. Any ungrounded number fails the answer, and each one is
listed in the reason so it can be inspected as a hallucination.

The harness applies this judge to every answered numeric question in
addition to the question's own judge.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import grounding
    >>> question = values.Question(
    ...     name="q", text="Total PAT", family="math", judge="number",
    ...     gold=values.Gold(kind="number", value=5))
    >>> trial = values.Trial(question=question, arm="full")
    >>> receipt = values.Receipt(
    ...     source="ledger", statement="SELECT ...", rows=((1234.567,),))
    >>> answer = values.Answer(
    ...     text="PAT was 1,234.57 and 9.", numbers=(1234.57, 9.0),
    ...     receipts=(receipt,))
    >>> verdict = grounding.Grounding().rule(trial, answer)
    >>> verdict.passed, verdict.reason
    (False, 'ungrounded numbers: 9')
"""

import math

from groundwork.core import values
from groundwork.evaluation.judges import number

RELATIVE = 1e-9
ROUNDING = 0.005


def grounded(value: float, observed: tuple[float, ...]) -> bool:
    """Reports whether a stated number matches an observed one.

    Args:
        value: A number the answer states.
        observed: Every number in the session's receipts.

    Returns:
        True when some observed number equals it within tolerance.
    """
    return any(
        math.isclose(value, seen, rel_tol=RELATIVE, abs_tol=ROUNDING)
        for seen in observed
    )


class Grounding:
    """Rules that every number an answer states came from a receipt.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "grounding"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether every stated number is grounded.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, listing each ungrounded number when it fails.
        """
        observed = tuple(
            value for receipt in answer.receipts for value in receipt.numbers()
        )
        ungrounded = [
            value
            for value in number.stated(answer)
            if not grounded(value, observed)
        ]
        reason = (
            "ungrounded numbers: "
            + ", ".join(f"{value:.15g}" for value in ungrounded)
            if ungrounded
            else "every number is grounded"
        )
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=not ungrounded,
            reason=reason,
            answer=answer,
        )
