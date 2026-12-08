# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Extraction: the judge of facts read from documents.

The gold value lists labelled records, each a mapping from field to
value. The answer's records are its receipts' rows, keyed by column
name. Each gold record is matched with the answer record that agrees
on the most fields; the answer passes when every field of every gold
record agrees, numbers within the gold tolerance. Field names compare
without regard to case. The reason reports agreement per field.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import extraction
    >>> gold = values.Gold(
    ...     kind="rows", value=[{"line": "pat", "value": 12.5}])
    >>> question = values.Question(
    ...     name="q", text="Extract PAT", family="documents",
    ...     judge="extraction", gold=gold)
    >>> trial = values.Trial(question=question, arm="full")
    >>> receipt = values.Receipt(
    ...     source="ledger", statement="SELECT ...",
    ...     columns=("LINE", "VALUE"), rows=(("pat", 12.0),))
    >>> answer = values.Answer(text="Extracted.", receipts=(receipt,))
    >>> extraction.Extraction().rule(trial, answer).reason
    '1 of 2 fields agree; record 1: value'
"""

from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import attestation
from groundwork.evaluation.judges import rows

Record = Mapping[str, object]


def labelled(gold: values.Gold) -> list[dict[str, object]]:
    """Reads the labelled records from a gold value.

    Args:
        gold: The question's gold.

    Returns:
        The records, with case-folded field names.

    Raises:
        groundwork.core.errors.Invalid: The gold does not list
            mappings.
    """
    value = gold.value
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise errors.Invalid(f"extraction gold must list records: {value!r}")
    records: list[dict[str, object]] = []
    for record in value:
        if not isinstance(record, Mapping):
            raise errors.Invalid(f"extraction record {record!r}")
        records.append(
            {str(field).casefold(): cell for field, cell in record.items()}
        )
    return records


def extracted(answer: values.Answer) -> list[dict[str, object]]:
    """Reads the records an answer extracted from its receipts.

    Args:
        answer: The answer to read.

    Returns:
        One record per data row, keyed by case-folded column name.
    """
    return [
        {
            column.casefold(): cell
            for column, cell in zip(receipt.columns, entry)
        }
        for receipt in answer.receipts
        if receipt.source != attestation.SOURCE
        for entry in receipt.rows
    ]


def wrong(gold: Record, found: Record, tolerance: float) -> list[str]:
    """Lists the fields on which an answer record disagrees with gold.

    Args:
        gold: The labelled record.
        found: An extracted record.
        tolerance: The allowed absolute difference between numbers.

    Returns:
        The disagreeing or missing fields, in gold order.
    """
    return [
        field
        for field, cell in gold.items()
        if field not in found or not rows.agree(found[field], cell, tolerance)
    ]


class Extraction:
    """Rules on extracted facts against a labelled sample, per field.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "extraction"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether every labelled field was extracted correctly.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, counting agreeing fields and naming the rest.

        Raises:
            groundwork.core.errors.Invalid: The gold does not list
                mappings.
        """
        tolerance = trial.question.gold.tolerance
        found = extracted(answer)
        total = agreed = 0
        problems: list[str] = []
        for place, gold in enumerate(labelled(trial.question.gold), 1):
            total += len(gold)
            fields = min(
                (wrong(gold, record, tolerance) for record in found),
                key=len,
                default=list(gold),
            )
            agreed += len(gold) - len(fields)
            if fields:
                joined = ", ".join(fields)
                problems.append(f"record {place}: {joined}")
        reason = f"{agreed} of {total} fields agree"
        if problems:
            reason += "; " + "; ".join(problems)
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=not problems,
            reason=reason,
            answer=answer,
        )
