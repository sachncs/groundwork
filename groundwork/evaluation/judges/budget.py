# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Budget: the judge of what an answer cost.

The gold value is the most bytes the answer's data calls may process
together. The answer passes when the bytes on all its receipts fit.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import budget
    >>> question = values.Question(
    ...     name="q", text="Orders today", family="cost",
    ...     judge="budget", gold=values.Gold(kind="outcome", value=1000))
    >>> trial = values.Trial(question=question, arm="full")
    >>> receipt = values.Receipt(
    ...     source="warehouse", statement="SELECT ...", bytes=1500)
    >>> answer = values.Answer(text="12 orders.", receipts=(receipt,))
    >>> budget.Budget().rule(trial, answer).reason
    'processed 1500 bytes; the budget is 1000'
"""

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import rows


class Budget:
    """Rules that an answer's data calls stay within a byte budget.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "budget"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer processed no more than the budget.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, stating the bytes used and the budget.

        Raises:
            groundwork.core.errors.Invalid: The gold is not a number.
        """
        limit = trial.question.gold.value
        if not rows.numeric(limit):
            raise errors.Invalid(f"budget gold is {limit!r}")
        used = sum(receipt.bytes for receipt in answer.receipts)
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=used <= limit,  # type: ignore[operator]
            reason=f"processed {used} bytes; the budget is {limit}",
            answer=answer,
        )
