# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Number: the judge of single numeric answers.

The answer passes when one of the numbers it states equals the gold
number within the gold tolerance. The stated numbers are the answer's
own list, or, when that is empty, the numbers read from its text.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import number
    >>> question = values.Question(
    ...     name="q", text="Total PAT", family="math", judge="number",
    ...     gold=values.Gold(kind="number", value=1234.5, tolerance=0.1))
    >>> trial = values.Trial(question=question, arm="full")
    >>> answer = values.Answer(text="PAT was 1,234.52 in total.")
    >>> number.Number().rule(trial, answer).passed
    True
"""

import math

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import grounding
from groundwork.evaluation.judges import rows


def stated(answer: values.Answer) -> tuple[float, ...]:
    """Lists the numbers an answer states.

    Args:
        answer: The answer to read.

    Returns:
        The answer's numbers, or those read from its text when the
        answer lists none.
    """
    return answer.numbers or grounding.numbers(answer.text)


class Number:
    """Rules on questions whose gold is one number.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "number"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer states the gold number.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, listing the numbers seen when it fails.

        Raises:
            groundwork.core.errors.Invalid: The gold is not a number.
        """
        gold = trial.question.gold
        if not rows.numeric(gold.value):
            raise errors.Invalid(f"number gold is {gold.value!r}")
        target = float(gold.value)  # type: ignore[arg-type]
        found = stated(answer)
        passed = any(
            math.isclose(value, target, rel_tol=1e-9, abs_tol=gold.tolerance)
            for value in found
        )
        reason = (
            f"found {target:.15g}"
            if passed
            else f"expected {target:.15g}, found {list(found)}"
        )
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=passed,
            reason=reason,
            answer=answer,
        )
