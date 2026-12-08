# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the judge reads numbers with the shared core reader."""

from groundwork.core import numbers
from groundwork.evaluation import grounding


def test_delegates() -> None:
    """The judge reads exactly as groundwork.core.numbers.read does."""
    for text in ("(1,234) and 12.5%", "FY2025 grew .5e1", "none"):
        assert grounding.numbers(text) == numbers.read(text)
    assert grounding.numbers("Loss $-7") == (-7.0,)
