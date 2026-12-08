# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: people's verified questions are read and checked."""

import pathlib
import tempfile

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import questions

REAL = """\
questions:
  - name: revenue
    text: What was revenue in FY2024?
    family: needle
    judge: number
    gold: {kind: number, value: 1200, tolerance: 0.5}
    tags: [critical]
  - name: salaries
    text: What do people earn?
    family: access
    judge: access
    gold: {kind: outcome, value: hr/salaries}
    expect: hidden
    identity: restricted
    split: dev
"""
ENTRY = (
    "questions:\n  - {name: q, text: '?', family: f, judge: number,"
    " gold: {kind: number, value: 1}"
)

# Each break is a questions file that must be refused.
BREAKS = (
    "[not, a, mapping]",
    "other: []\n",
    "questions: {}\n",
    "questions: text\n",
    "questions: [text]\n",
    "questions: [{name: q}]\n",
    ENTRY + ", owner: x}]\n",
    ENTRY + ", expect: maybe}]\n",
    ENTRY + ", split: train}]\n",
    ENTRY + ", tags: critical}]\n",
    ENTRY + ", tags: [1]}]\n",
    ENTRY + ", identity: 7}]\n",
    ENTRY.replace("text: '?'", "text: ''") + "}]\n",
    ENTRY.replace("name: q", "name: 3") + "}]\n",
    ENTRY.replace("kind: number", "kind: guess") + "}]\n",
    ENTRY.replace(", value: 1", "") + "}]\n",
    ENTRY.replace("value: 1", "value: 1, tolerance: -1") + "}]\n",
    ENTRY.replace("value: 1", "value: 1, tolerance: yes") + "}]\n",
    ENTRY.replace("value: 1", "value: 1, oracle: dual") + "}]\n",
    ENTRY.replace("gold: {kind: number, value: 1}", "gold: 1") + "}]\n",
    ENTRY + "}, {name: q, text: '?', family: f, judge: number,"
    " gold: {kind: number, value: 2}}]\n",
    "questions: [{name: q\n",
)


def test_load() -> None:
    """Every key is read, with authority gold and holdout by default."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "real.yaml"
        path.write_text(REAL, encoding="utf-8")
        revenue, salaries = questions.load(path)
    assert revenue == values.Question(
        name="revenue",
        text="What was revenue in FY2024?",
        family="needle",
        judge="number",
        gold=values.Gold(
            kind="number", value=1200, tolerance=0.5, oracle="authority"
        ),
        split=values.Split.HOLDOUT,
        tags=("critical",),
    )
    assert salaries.expect == values.Expectation.HIDDEN
    assert salaries.identity == "restricted"
    assert salaries.split == values.Split.DEV
    assert salaries.gold.value == "hr/salaries"
    assert salaries.gates and salaries.tags == ()


@pytest.mark.parametrize("source", BREAKS)
def test_refuses(source: str) -> None:
    """A malformed questions file raises Invalid, never a default.

    Args:
        source: The broken file's text.
    """
    with pytest.raises(errors.Invalid):
        questions.parse(source)


def test_missing() -> None:
    """A file that cannot be read raises Invalid."""
    with pytest.raises(errors.Invalid):
        questions.load(pathlib.Path("/nonexistent/real.yaml"))
