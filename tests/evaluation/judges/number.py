# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the number judge."""

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import number
from tests.conformance import judges
from tests.evaluation.judges import trial


def test_conformance() -> None:
    """The gold number within tolerance passes; another fails."""
    judges.verify(
        number.Number(),
        trial("number", 1234.5, tolerance=0.1),
        values.Answer(text="PAT", numbers=(7.0, 1234.45)),
        values.Answer(text="PAT", numbers=(1234.7,)),
    )


def test_text() -> None:
    """Without listed numbers, the text's numbers are read."""
    subject = number.Number()
    verdict = subject.rule(
        trial("number", -12), values.Answer(text="A loss of (12).")
    )
    assert verdict.passed
    verdict = subject.rule(trial("number", 5), values.Answer(text="Six."))
    assert verdict.reason == "expected 5, found []"


def test_invalid() -> None:
    """A gold that is not a number is a broken question."""
    with pytest.raises(errors.Invalid):
        number.Number().rule(trial("number", "5"), values.Answer(text="5"))
