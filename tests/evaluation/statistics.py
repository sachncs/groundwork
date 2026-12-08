# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: majority, lift, resolution and health."""

import pytest
from hypothesis import given
from hypothesis import strategies

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import statistics

QUESTION = values.Question(
    name="q",
    text="?",
    family="f",
    judge="number",
    gold=values.Gold(kind="number", value=[1]),
)
PAIRS = strategies.lists(
    strategies.tuples(strategies.booleans(), strategies.booleans()),
    min_size=1,
    max_size=40,
)


def ruled(*passes: bool) -> list[values.Verdict]:
    """Builds one verdict per run of a question.

    Args:
        *passes: Whether each run passed.

    Returns:
        The verdicts.
    """
    return [
        values.Verdict(values.Trial(QUESTION, "full", run), "number", passed)
        for run, passed in enumerate(passes)
    ]


def test_majority() -> None:
    """A question is correct when more than half its runs pass."""
    assert statistics.majority(ruled(True, True, False))
    assert not statistics.majority(ruled(True, False, False))
    assert not statistics.majority(ruled(True, False))
    assert statistics.majority(ruled(True))
    assert not statistics.majority([])


@given(PAIRS, strategies.integers(min_value=0, max_value=1000))
def test_contains(pairs: list[tuple[bool, bool]], seed: int) -> None:
    """The interval always contains the estimate, inside [-1, 1].

    Args:
        pairs: Each question's outcome for the two arms.
        seed: The resampling seed.
    """
    first, second = zip(*pairs)
    interval = statistics.lift(first, second, seed, resamples=200)
    assert -1 <= interval.low <= interval.estimate <= interval.high <= 1
    expected = (sum(first) - sum(second)) / len(pairs)
    assert interval.estimate == pytest.approx(expected)


@given(PAIRS, strategies.integers(min_value=0, max_value=1000))
def test_symmetry(pairs: list[tuple[bool, bool]], seed: int) -> None:
    """Swapping the arms negates the estimate and mirrors the bounds.

    Args:
        pairs: Each question's outcome for the two arms.
        seed: The resampling seed.
    """
    first, second = zip(*pairs)
    forward = statistics.lift(first, second, seed, resamples=200)
    backward = statistics.lift(second, first, seed, resamples=200)
    assert backward == statistics.Interval(
        -forward.estimate, -forward.high, -forward.low
    )


def test_repeatable() -> None:
    """The same seed gives the same interval; the default draws many."""
    first = [True] * 20 + [False] * 10
    second = [True] * 12 + [False] * 18
    interval = statistics.lift(first, second, seed=1)
    assert interval == statistics.lift(first, second, seed=1)
    assert interval.low > 0
    assert interval.estimate == pytest.approx(8 / 30)


def test_lift() -> None:
    """Lift needs paired, non-empty outcomes and resamples."""
    with pytest.raises(errors.Invalid):
        statistics.lift([True], [True, False], seed=0)
    with pytest.raises(errors.Invalid):
        statistics.lift([], [], seed=0)
    with pytest.raises(errors.Invalid):
        statistics.lift([True], [False], seed=0, resamples=0)


def test_resolution() -> None:
    """Resolution matches the documented half-widths."""
    assert round(statistics.resolution(0.15, 30), 3) == 0.116
    assert round(statistics.resolution(0.15, 100), 3) == 0.064
    assert statistics.resolution(0.0, 10) == 0.0
    with pytest.raises(errors.Invalid):
        statistics.resolution(0.15, 0)
    with pytest.raises(errors.Invalid):
        statistics.resolution(1.5, 10)


def test_health() -> None:
    """Trials without a verdict or an answer count as silent."""
    trials = [values.Trial(QUESTION, "full", run) for run in range(4)]
    answer = values.Answer(text="1")
    verdicts = [
        values.Verdict(trials[0], "number", True, answer=answer),
        values.Verdict(trials[1], "number", False, answer=answer),
        values.Verdict(trials[2], "number", False, reason="Denial"),
    ]
    assert statistics.health(trials, verdicts) == 0.5
    assert statistics.health([], verdicts) == 0.0
    assert statistics.CEILING == 0.05


def test_paired() -> None:
    """Paired scores give the mean difference, wider at 95% than 90%."""
    first = [1.0, 0.5, 1.0, 0.0, 1.0, 0.5] * 5
    second = [0.5, 0.5, 0.0, 0.0, 1.0, 0.0] * 5
    wide = statistics.paired(first, second, seed=3, resamples=500)
    narrow = statistics.paired(
        first, second, seed=3, resamples=500, confidence=0.5
    )
    assert wide.estimate == pytest.approx(1 / 3)
    assert wide.low <= narrow.low <= narrow.high <= wide.high
    with pytest.raises(errors.Invalid):
        statistics.paired([1.0], [1.0], seed=0, confidence=1.0)
    with pytest.raises(errors.Invalid):
        statistics.paired([1.0], [], seed=0)


@given(PAIRS, strategies.integers(min_value=0, max_value=1000))
def test_agrees(pairs: list[tuple[bool, bool]], seed: int) -> None:
    """Lift is the paired difference of outcomes at 90% confidence.

    Args:
        pairs: Each question's outcome for the two arms.
        seed: The resampling seed.
    """
    first, second = zip(*pairs)
    assert statistics.lift(
        first, second, seed, resamples=100
    ) == statistics.paired(first, second, seed, 100, statistics.CONFIDENCE)


def test_detectable() -> None:
    """Fewer questions or noisier ones raise the detectable effect."""
    few = statistics.detectable([1.0, -1.0, 0.0, 0.0] * 5)
    many = statistics.detectable([1.0, -1.0, 0.0, 0.0] * 50)
    assert many < few
    assert many == pytest.approx(
        (statistics.BOUND + statistics.POWER) * (0.5 * 200 / 199 / 200) ** 0.5
    )
    agreeing = statistics.detectable([0.0] * 4)
    assert agreeing == pytest.approx(
        (statistics.BOUND + statistics.POWER) * 0.25
    )
    assert statistics.detectable([0.5]) == float("inf")
