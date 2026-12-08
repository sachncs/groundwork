# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Attestation: the judge that a metric's attester ran and passed.

A certified metric's value is only trusted when its attester checked
it in the same session. The server reports each attester run as a
receipt by this convention:

* the receipt's source is "attester";
* its statement starts with the metric's concept path, the marker;
* its rows are exactly one row holding True when the check passed.

The gold value is the metric path the answer must have attested. When
it is not text, any passing attester receipt satisfies the judge.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import attestation
    >>> question = values.Question(
    ...     name="q", text="PAT for X", family="math",
    ...     judge="attestation",
    ...     gold=values.Gold(kind="outcome", value="metrics/pat"))
    >>> trial = values.Trial(question=question, arm="full")
    >>> receipt = values.Receipt(
    ...     source="attester", statement="metrics/pat entity=X",
    ...     rows=((True,),))
    >>> answer = values.Answer(text="PAT was 5.", receipts=(receipt,))
    >>> attestation.Attestation().rule(trial, answer).passed
    True
"""

from groundwork.core import values

SOURCE = "attester"
PASSED: tuple[tuple[object, ...], ...] = ((True,),)


class Attestation:
    """Rules that a metric answer carries a passing attester receipt.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "attestation"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the gold metric was attested and passed.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, saying whether the attester ran and passed.
        """
        value = trial.question.gold.value
        marker = value if isinstance(value, str) else ""
        runs = [
            receipt
            for receipt in answer.receipts
            if receipt.source == SOURCE
            and receipt.statement.startswith(marker)
        ]
        passed = any(receipt.rows == PASSED for receipt in runs)
        metric = marker or "the metric"
        if passed:
            reason = f"the attester for {metric} passed"
        elif runs:
            reason = f"the attester for {metric} failed"
        else:
            reason = f"no attester ran for {metric}"
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=passed,
            reason=reason,
            answer=answer,
        )
