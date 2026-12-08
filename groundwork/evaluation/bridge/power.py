# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Power: whether a paired comparison could have shown a difference.

Two arms scored on the same questions are compared by the mean of
their paired differences, with a 95% paired bootstrap interval and
the minimum detectable effect at 80% power for that many questions
and that much paired variance. A small group, such as the novel
questions of one database, can leave the interval spanning zero even
when one arm truly helps, so the verdict says which case it is:

* "win" or "loss" when the interval excludes zero;
* "underpowered" when it includes zero and the detectable effect is
  more than five points, so the group is too small to decide; and
  always for fewer than ten questions, where a bootstrap interval
  cannot be trusted: two questions that agree give a zero-width
  interval;
* "flat" when it includes zero and the group could have shown a
  five-point difference, so there is likely none that large.

For example:

    >>> from groundwork.evaluation.bridge import power
    >>> found = power.contrast([1.0, 1.0, 0.0] * 10, [0.0, 1.0, 0.0] * 10,
    ...                        seed=7, resamples=200, binary=True)
    >>> found.count, round(found.discordance, 3), found.verdict
    (30, 0.333, 'win')
"""

import dataclasses
import math
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.evaluation import statistics

MARGIN = 0.05
MINIMUM = 10
CONFIDENCE = 0.95
WIN = "win"
LOSS = "loss"
UNDERPOWERED = "underpowered"
FLAT = "flat"


@dataclasses.dataclass(frozen=True, slots=True)
class Comparison:
    """A paired comparison of two arms on the same questions.

    Attributes:
        count: How many questions were paired.
        effect: The mean difference, first arm minus second.
        low: The lower bound of the 95% interval.
        high: The upper bound of the 95% interval.
        detectable: The minimum detectable effect at 80% power;
            infinite for fewer than two questions.
        discordance: For pass or fail outcomes, the share of
            questions whose outcome differs between the arms; None
            for scores.
        verdict: "win", "loss", "underpowered" or "flat".
    """

    count: int
    effect: float
    low: float
    high: float
    detectable: float
    discordance: float | None
    verdict: str


def judge(low: float, high: float, detectable: float, count: int) -> str:
    """Names what a comparison's interval and power say.

    Args:
        low: The interval's lower bound.
        high: The interval's upper bound.
        detectable: The minimum detectable effect.
        count: How many questions were paired.

    Returns:
        "underpowered" for fewer than MINIMUM questions; else "win"
        or "loss" when the interval excludes zero, otherwise
        "underpowered" when the detectable effect exceeds MARGIN and
        "flat" when it does not.
    """
    if count < MINIMUM:
        return UNDERPOWERED
    if low > 0:
        return WIN
    if high < 0:
        return LOSS
    return UNDERPOWERED if detectable > MARGIN else FLAT


def contrast(
    first: Sequence[float],
    second: Sequence[float],
    seed: int,
    resamples: int = 2000,
    binary: bool = False,
) -> Comparison:
    """Compares two arms' scores on the same questions.

    Args:
        first: Each question's score for the first arm.
        second: The same questions' scores for the second arm.
        seed: The seed for resampling.
        resamples: How many bootstrap resamples to draw.
        binary: True when the scores are pass or fail outcomes, so
            the discordance is reported.

    Returns:
        The comparison.

    Raises:
        groundwork.core.errors.Invalid: The arms cover different
            question counts or there are no resamples.
    """
    if len(first) != len(second):
        raise errors.Invalid("the arms need the same questions")
    count = len(first)
    differences = [one - two for one, two in zip(first, second)]
    discordance = (
        sum(1 for value in differences if value) / count
        if binary and count
        else None
    )
    if not count:
        return Comparison(
            0, 0.0, 0.0, 0.0, math.inf, discordance, UNDERPOWERED
        )
    interval = statistics.paired(first, second, seed, resamples, CONFIDENCE)
    detectable = statistics.detectable(differences)
    return Comparison(
        count=count,
        effect=interval.estimate,
        low=interval.low,
        high=interval.high,
        detectable=detectable,
        discordance=discordance,
        verdict=judge(interval.low, interval.high, detectable, count),
    )
