# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Statistics: how verdicts become numbers a gate can trust.

A question is correct for an arm when most of its runs pass. Arms are
compared on the same questions, so the lift between two arms is a
paired difference with a 90% paired bootstrap interval. Resolution
says how small a lift the question count can detect, and health says
whether enough trials produced output for any headline at all.

Scores that are not pass or fail, such as a share of columns found,
are compared the same way by paired, at any confidence, and
detectable says how large a true difference the questions could show
with 80% power, so a comparison too small to decide is told apart
from one that found no difference.

Randomness comes from a random.Random seeded by the caller, so every
number is reproducible.

For example:

    >>> from groundwork.evaluation import statistics
    >>> interval = statistics.lift(
    ...     [True, True, False, True], [True, False, False, False],
    ...     seed=7, resamples=1000)
    >>> interval.estimate
    0.5
    >>> interval.low <= interval.estimate <= interval.high
    True
    >>> round(statistics.resolution(0.15, 30), 3)
    0.116
    >>> statistics.paired([1.0, 0.5, 0.0], [0.5, 0.5, 0.0], seed=7,
    ...                   resamples=200).estimate
    0.16666666666666666
    >>> round(statistics.detectable([0.5, 0.0, 0.0, 0.5]), 3)
    0.7
"""

import dataclasses
import math
import random
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values

Z = 1.645
CONFIDENCE = 0.90
CEILING = 0.05
# The normal quantiles of a two-sided 95% test and of 80% power.
BOUND = 1.959964
POWER = 0.841621


@dataclasses.dataclass(frozen=True, slots=True)
class Interval:
    """A point estimate with its confidence interval.

    Attributes:
        estimate: The observed value.
        low: The lower bound.
        high: The upper bound.
    """

    estimate: float
    low: float
    high: float


def majority(verdicts: Sequence[values.Verdict]) -> bool:
    """Rules a question correct when most of its runs passed.

    With three runs that is two or more; in general, more than half.

    Args:
        verdicts: The verdicts of one question for one arm, one per
            run.

    Returns:
        True when more than half the verdicts passed.
    """
    passed = sum(1 for verdict in verdicts if verdict.passed)
    return 2 * passed > len(verdicts)


def lift(
    first: Sequence[bool],
    second: Sequence[bool],
    seed: int,
    resamples: int = 10000,
) -> Interval:
    """Estimates how much more accurate one arm is than another.

    The questions are resampled with replacement, keeping each
    question's pair of outcomes together, and the interval is the
    middle 90% of the resampled differences. The bounds are widened,
    if ever needed, to include the estimate. Swapping the arms negates
    the estimate and mirrors the interval exactly.

    Args:
        first: Whether each question was correct for the first arm.
        second: Whether the same questions, in the same order, were
            correct for the second arm.
        seed: The seed for resampling.
        resamples: How many bootstrap resamples to draw.

    Returns:
        The accuracy difference, first minus second, with its
        interval.

    Raises:
        groundwork.core.errors.Invalid: The arms cover different
            question counts, there are no questions, or no resamples.
    """
    return paired(first, second, seed, resamples, CONFIDENCE)


def paired(
    first: Sequence[float],
    second: Sequence[float],
    seed: int,
    resamples: int = 10000,
    confidence: float = 0.95,
) -> Interval:
    """Estimates the mean difference of two arms' paired scores.

    The questions are resampled with replacement, keeping each
    question's pair of scores together, and the interval is the
    middle share of the resampled mean differences that the
    confidence names. The bounds are widened, if ever needed, to
    include the estimate.

    Args:
        first: Each question's score for the first arm.
        second: The same questions' scores, in the same order, for
            the second arm.
        seed: The seed for resampling.
        resamples: How many bootstrap resamples to draw.
        confidence: The share of resampled differences the interval
            spans, between zero and one.

    Returns:
        The mean difference, first minus second, with its interval.

    Raises:
        groundwork.core.errors.Invalid: The arms cover different
            question counts, there are no questions, no resamples, or
            the confidence is not between zero and one.
    """
    if len(first) != len(second):
        raise errors.Invalid("the arms need the same questions")
    if not first or resamples < 1:
        raise errors.Invalid("a comparison needs questions and resamples")
    if not 0 < confidence < 1:
        raise errors.Invalid(f"confidence {confidence} is not a share")
    count = len(first)
    differences = [float(one) - float(two) for one, two in zip(first, second)]
    generator = random.Random(seed)
    places = range(count)
    spread = sorted(
        sum(differences[place] for place in generator.choices(places, k=count))
        / count
        for _ in range(resamples)
    )
    tail = math.floor((1 - confidence) / 2 * (resamples - 1))
    estimate = sum(differences) / count
    return Interval(
        estimate=estimate,
        low=min(spread[tail], estimate),
        high=max(spread[resamples - 1 - tail], estimate),
    )


def detectable(differences: Sequence[float]) -> float:
    """Gives the smallest true difference the questions could show.

    This is the minimum detectable effect of a two-sided 95% test at
    80% power: (1.960 + 0.842) times the square root of the paired
    differences' variance over the question count. For pass or fail
    outcomes that variance follows the share of discordant questions.
    The variance is never taken below one over the count, so a few
    questions that happen to agree do not claim a precision they
    lack.

    Args:
        differences: Each question's score for one arm minus its
            score for the other.

    Returns:
        The minimum detectable effect, in the scores' units; infinite
        for fewer than two questions.
    """
    count = len(differences)
    if count < 2:
        return math.inf
    mean = sum(differences) / count
    variance = sum((value - mean) ** 2 for value in differences) / (count - 1)
    return (BOUND + POWER) * math.sqrt(max(variance, 1 / count) / count)


def resolution(discordant: float, count: int) -> float:
    """Gives the half-width of the lift interval a holdout can reach.

    This is the approximation 1.645 times the square root of the
    discordant share over the question count.

    Args:
        discordant: The share of questions whose outcome differs
            between the two arms.
        count: The number of questions.

    Returns:
        The achievable half-width, as a share.

    Raises:
        groundwork.core.errors.Invalid: The count is not positive or
            the share is outside zero to one.
    """
    if count < 1 or not 0 <= discordant <= 1:
        raise errors.Invalid(f"resolution of {discordant} over {count}")
    return Z * math.sqrt(discordant / count)


def mark(trial: values.Trial) -> tuple[str, str, int]:
    """Names a trial by question, arm and run.

    Trials hold gold values that may not be hashable, so they are
    matched by this mark instead of by value.

    Args:
        trial: A trial.

    Returns:
        The question name, the arm and the run.
    """
    return (trial.question.name, trial.arm, trial.run)


def health(
    trials: Sequence[values.Trial], verdicts: Sequence[values.Verdict]
) -> float:
    """Measures the share of trials that produced no output.

    A trial has no output when it has no verdict, or its verdict holds
    no answer because answering failed. When the share is above
    CEILING the run's headline must be withheld.

    Args:
        trials: The trials the run was responsible for.
        verdicts: The verdicts the run produced.

    Returns:
        The share of trials without output, zero for no trials.
    """
    if not trials:
        return 0.0
    answered = {
        mark(verdict.trial)
        for verdict in verdicts
        if verdict.answer is not None
    }
    silent = sum(1 for trial in trials if mark(trial) not in answered)
    return silent / len(trials)
