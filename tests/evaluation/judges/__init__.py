# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every judge, with the trials and answers they share."""

from groundwork.core import values


def trial(
    judge: str,
    value: object,
    expect: values.Expectation = values.Expectation.ANSWERED,
    tolerance: float = 0.0,
) -> values.Trial:
    """Builds a trial of one question for a judge.

    Args:
        judge: The judge's name.
        value: The gold value.
        expect: The expected outcome.
        tolerance: The gold tolerance.

    Returns:
        A trial of the full arm.
    """
    question = values.Question(
        name="q",
        text="What is it?",
        family="test",
        judge=judge,
        gold=values.Gold(kind="rows", value=value, tolerance=tolerance),
        expect=expect,
    )
    return values.Trial(question=question, arm="full")


def result(
    *rows: tuple[object, ...],
    columns: tuple[str, ...] = (),
    source: str = "warehouse",
) -> values.Answer:
    """Builds an answer whose one receipt holds the given rows.

    Args:
        *rows: The result rows.
        columns: The result's column names.
        source: The receipt's source.

    Returns:
        The answer.
    """
    receipt = values.Receipt(
        source=source, statement="SELECT 1", columns=columns, rows=rows
    )
    return values.Answer(text="Here it is.", receipts=(receipt,))
