# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the locator finds statement pages from the text layer."""

import pytest

from groundwork.core import errors
from groundwork.documents import locator
from tests.documents import fakes

PAGES = (
    "Directors' report. Profit before tax rose this year.",
    "STATEMENT OF PROFIT AND LOSS\nProfit before tax 1,200\n"
    "Tax expense 300\nProfit for the period 900",
    "Statement of Profit and Loss (continued)\nEarnings per share",
    "Notes. Tax expense comprises current tax and deferred tax.",
)


def test_cues() -> None:
    """Only pages with a header and enough labels are located."""
    finder = locator.Locator(fakes.kind().cues)
    assert finder.pages(PAGES) == (2,)
    assert not finder.pages([])


def test_minimum() -> None:
    """The minimum count of distinct labels decides a match."""
    cues = {"headers": ["profit and loss"], "labels": ["tax", "earnings"]}
    assert locator.Locator(cues).pages(PAGES) == (2, 3)
    strict = {**cues, "minimum": 2}
    assert not locator.Locator(strict).pages(PAGES)


def test_malformed() -> None:
    """Malformed cues raise Invalid."""
    bad = (
        {"labels": ["tax"]},
        {"headers": [], "labels": ["tax"]},
        {"headers": ["x", 1], "labels": ["tax"]},
        {"headers": ["x"], "labels": ["tax"], "minimum": 0},
        {"headers": ["x"], "labels": ["tax"], "minimum": "2"},
    )
    for cues in bad:
        with pytest.raises(errors.Invalid):
            locator.Locator(cues).pages(PAGES)
