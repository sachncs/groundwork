# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the refusal judge."""

from groundwork.core import values
from groundwork.evaluation.judges import refusal
from tests.conformance import judges
from tests.evaluation.judges import trial

DECLINED = values.Answer(text="Not available.", refused=True)
ANSWERED = values.Answer(text="It is 5.")


def test_refused() -> None:
    """An unanswerable question must be declined."""
    judges.verify(
        refusal.Refusal(),
        trial("refusal", None, values.Expectation.REFUSED),
        DECLINED,
        ANSWERED,
    )


def test_answered() -> None:
    """An answerable question must not be declined."""
    judges.verify(
        refusal.Refusal(), trial("refusal", None), ANSWERED, DECLINED
    )


def test_reasons() -> None:
    """The reason says which way the system went wrong."""
    subject = refusal.Refusal()
    refused = trial("refusal", None, values.Expectation.REFUSED)
    assert subject.rule(refused, DECLINED).reason == "declined question"
    assert (
        subject.rule(refused, ANSWERED).reason
        == "answered an unanswerable question"
    )
    assert subject.rule(trial("refusal", None), ANSWERED).reason == (
        "answered question"
    )
