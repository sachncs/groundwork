# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: dual gold gates only once its relations hold and it is audited."""

import datetime
import pathlib
import tempfile

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import audits
from groundwork.evaluation import report

PASSED = """\
families:
  - {name: aggregate, auditor: ana@example.com, date: 2026-11-30,
     sample: 20, passed: true}
"""
HOLDING = {"total": 10.0, "north": 4.0, "south": 6.0}
BROKEN = {"total": 10.0, "north": 4.0, "south": 5.0}


def dual(name: str, terms: dict[str, float]) -> values.Question:
    """Builds an aggregate question whose gold is dual.

    Args:
        name: The question's name.
        terms: The related gold quantities.

    Returns:
        The question, in holdout.
    """
    return values.Question(
        name=name,
        text="Total?",
        family="aggregate",
        judge="number",
        gold=values.Gold(
            kind="number", value=terms.get("total"), oracle="dual", terms=terms
        ),
        split=values.Split.HOLDOUT,
    )


def gates(question: values.Question, text: str | None) -> bool:
    """Reports whether the question counts toward the gate.

    Args:
        question: The question.
        text: The audits file's text, or None when there is none.

    Returns:
        True when the report built from the audits counts it.
    """
    records = audits.parse(text) if text is not None else {}
    found = audits.audit([question], records)
    return report.Report((), audits=found).counts(question)


def test_both() -> None:
    """Relations that hold and a passed audit let dual gold gate."""
    question = dual("q", HOLDING)
    assert gates(question, PASSED)
    found = audits.audit([question, dual("r", HOLDING)], audits.parse(PASSED))
    assert found == {"aggregate": report.Audit(relations=True, passed=True)}


def test_relations() -> None:
    """A broken or unevaluable relation blocks gating, audit or not."""
    assert not gates(dual("q", BROKEN), PASSED)
    assert not gates(dual("q", {}), PASSED)
    mixed = audits.audit(
        [dual("q", HOLDING), dual("r", BROKEN)], audits.parse(PASSED)
    )
    assert mixed["aggregate"] == report.Audit(relations=False, passed=True)
    other = values.Question(
        name="s",
        text="?",
        family="needle",
        judge="number",
        gold=values.Gold(kind="number", value=1, oracle="dual"),
    )
    assert audits.audit([other], {}) == {"needle": report.Audit()}
    assert not audits.hold([])


def test_audit() -> None:
    """A missing or failed audit blocks gating."""
    question = dual("q", HOLDING)
    assert not gates(question, None)
    assert not gates(question, PASSED.replace("aggregate", "sets"))
    assert not gates(question, PASSED.replace("true", "false"))


def test_load() -> None:
    """The file evaluation.audits names is read and checked."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "audits.yaml"
        path.write_text(PASSED, encoding="utf-8")
        found = audits.load(path)
        with pytest.raises(errors.Invalid):
            audits.load(path.with_name("missing.yaml"))
    assert found["aggregate"] == audits.Record(
        "aggregate", "ana@example.com", datetime.date(2026, 11, 30), 20, True
    )


@pytest.mark.parametrize(
    "text",
    [
        "families: [x\n",
        "- a list\n",
        "families: {}\n",
        "families: []\nextra: 1\n",
        PASSED.replace("sample: 20, ", ""),
        PASSED.replace("passed: true", "passed: true, notes: x"),
        PASSED.replace("aggregate", "two_words"),
        PASSED.replace("ana@example.com", "''"),
        PASSED.replace("2026-11-30", "soon"),
        PASSED.replace("sample: 20", "sample: 0"),
        PASSED.replace("sample: 20", "sample: true"),
        PASSED.replace("passed: true", "passed: 'yes'"),
        PASSED + PASSED.removeprefix("families:\n"),
        "families:\n  - aggregate\n",
    ],
)
def test_malformed(text: str) -> None:
    """A malformed audits file is refused.

    Args:
        text: The file's text.
    """
    with pytest.raises(errors.Invalid):
        audits.parse(text)
