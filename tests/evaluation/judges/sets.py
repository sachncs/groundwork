# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the sets judge."""

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import sets
from tests.conformance import judges
from tests.evaluation.judges import result
from tests.evaluation.judges import trial


def test_conformance() -> None:
    """Members match regardless of order, case and spacing."""
    judges.verify(
        sets.Sets(),
        trial("sets", ["Acme  Ltd", "Bolt"]),
        result(("bolt", 1), (" ACME ltd",)),
        result(("bolt",), ("acme",)),
    )


def test_text() -> None:
    """Without a data call, members are read from the text."""
    verdict = sets.Sets().rule(
        trial("sets", ["a", "b"]), values.Answer(text="A\nc;")
    )
    assert verdict.reason == "missing ['b'], extra ['c']"


def test_invalid() -> None:
    """Gold that is not a list of members is a broken question."""
    with pytest.raises(errors.Invalid):
        sets.Sets().rule(trial("sets", "a, b"), result())
    with pytest.raises(errors.Invalid):
        sets.Sets().rule(trial("sets", 5), result())
