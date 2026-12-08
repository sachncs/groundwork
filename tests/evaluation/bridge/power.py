# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: telling an underpowered comparison from a flat one."""

import math

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import power


def test_judge() -> None:
    """The interval decides, unless the group is too small to."""
    assert power.judge(0.01, 0.2, 0.3, 50) == power.WIN
    assert power.judge(-0.2, -0.01, 0.3, 50) == power.LOSS
    assert power.judge(-0.1, 0.1, 0.3, 50) == power.UNDERPOWERED
    assert power.judge(-0.01, 0.01, 0.04, 50) == power.FLAT
    assert power.judge(0.5, 0.9, 0.04, power.MINIMUM - 1) == (
        power.UNDERPOWERED
    )


def test_contrast() -> None:
    """A large clear lift wins; a small group never decides."""
    many = power.contrast([1.0] * 40, [0.0] * 30 + [1.0] * 10, seed=1)
    assert many.verdict == power.WIN and many.effect == pytest.approx(0.75)
    assert many.discordance is None
    same = power.contrast([0.5] * 400, [0.5] * 400, seed=1, binary=True)
    assert same.verdict == power.FLAT and same.discordance == 0.0
    few = power.contrast([1.0, 1.0], [0.0, 0.0], seed=1, binary=True)
    assert few.verdict == power.UNDERPOWERED and few.discordance == 1.0
    empty = power.contrast([], [], seed=1, binary=True)
    assert empty.count == 0 and math.isinf(empty.detectable)
    assert empty.verdict == power.UNDERPOWERED and empty.discordance is None
    with pytest.raises(errors.Invalid):
        power.contrast([1.0], [], seed=1)
