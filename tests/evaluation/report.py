# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: report numbers and their renderings."""

import dataclasses
import json

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import report

ANSWER = values.Answer(text="42")
DEV = values.Split.DEV
HOLDOUT = values.Split.HOLDOUT


def ask(
    name: str, split: values.Split = DEV, gates: bool = True
) -> values.Question:
    """Builds a question.

    Args:
        name: The question name.
        split: The split it belongs to.
        gates: Whether it gates.

    Returns:
        The question.
    """
    return values.Question(
        name=name,
        text="?",
        family="test",
        judge="number",
        gold=values.Gold(kind="number", value=42),
        split=split,
        gates=gates,
    )


def verdicts(
    question: values.Question, arm: str, *passes: bool
) -> list[values.Verdict]:
    """Builds one verdict per run of a question for an arm.

    Args:
        question: The question.
        arm: The arm.
        *passes: Whether each run passed.

    Returns:
        The verdicts.
    """
    return [
        values.Verdict(
            trial=values.Trial(question, arm, run),
            judge="number",
            passed=passed,
            reason="" if passed else "expected 42, found [41.0]",
            answer=ANSWER,
        )
        for run, passed in enumerate(passes)
    ]


def sample() -> report.Report:
    """Builds a report of two arms over dev, holdout and an extra pool.

    Returns:
        The report.
    """
    found: list[values.Verdict] = []
    for name in "abcdefgh":
        question = ask(name, HOLDOUT)
        found += verdicts(question, "full", True, True, name != "h")
        found += verdicts(question, "stripped", *[name < "d"] * 3)
    found += verdicts(ask("x"), "full", True, False, True)
    found += verdicts(ask("x"), "stripped", True, True, True)
    found += verdicts(ask("y", gates=False), "full", False, False, False)
    found += verdicts(ask("y", gates=False), "stripped", True, True, True)
    found += verdicts(ask("z"), "full", True, True, True)
    found += verdicts(ask("z"), "stripped", False, False, True)
    return report.Report(
        verdicts=tuple(found), pools={"z": "synthetic"}, resamples=500
    )


def test_accuracy() -> None:
    """Accuracy counts majority-correct gating questions per pool."""
    result = sample()
    assert result.arms() == ("full", "stripped")
    assert result.accuracy("full", HOLDOUT) == 1.0
    assert result.accuracy("stripped", HOLDOUT) == 3 / 8
    assert result.accuracy("full", DEV) == 1.0
    assert result.accuracy("stripped", DEV) == 0.5
    assert result.accuracy("stripped", DEV, "gold") == 1.0
    assert result.accuracy("stripped", DEV, "synthetic") == 0.0
    with pytest.raises(errors.Invalid):
        result.accuracy("full", HOLDOUT, "synthetic")


def test_lift() -> None:
    """Lift pairs the arms on the same gating questions."""
    result = sample()
    interval = result.lift("full", "stripped", HOLDOUT)
    assert interval.estimate == 5 / 8
    assert 0 < interval.low <= interval.estimate <= interval.high
    assert result.lift("full", "stripped", DEV, "gold").estimate == 0.0
    assert result.lift("full", "stripped", DEV).estimate == 0.5
    assert result.resolution("full", "stripped", HOLDOUT) == pytest.approx(
        1.645 * (5 / 8 / 8) ** 0.5
    )


def test_flips() -> None:
    """Flips name fixed, broken and unstable questions, gating or no."""
    result = sample()
    assert result.flips("stripped", "full", "gold") == {
        "d": "fixed",
        "e": "fixed",
        "f": "fixed",
        "g": "fixed",
        "h": "fixed",
        "x": "unstable",
        "y": "broken",
    }
    assert result.flips("stripped", "full", "synthetic") == {"z": "fixed"}
    assert result.flips("full", "stripped", "synthetic") == {"z": "broken"}


def test_health() -> None:
    """Missing trials and answerless verdicts count against health."""
    question = ask("a")
    trials = tuple(values.Trial(question, "full", run) for run in range(10))
    answered = verdicts(question, "full", *[True] * 9)
    result = report.Report(verdicts=tuple(answered), trials=trials)
    assert result.health() == pytest.approx(0.1)
    assert result.withheld()
    assert not sample().withheld()
    assert sample().health() == 0.0


def test_markdown() -> None:
    """Markdown shows the headline, flips, questions and failures."""
    text = sample().markdown()
    assert text.startswith("# Evaluation report\n")
    assert "Health: 0.0% of trials gave no output." in text
    assert "| gold | holdout | full | 8 | 100.0% |" in text
    assert "| gold | holdout | full over stripped | +62.5% |" in text
    assert "## Flips from stripped to full" in text
    assert "| y | broken |" in text
    assert "| y | gold | dev | no | 0/3 | 3/3 |" in text
    assert "| z | synthetic | dev | yes | 3/3 | 1/3 |" in text
    assert "| x | full | 1 | number | expected 42, found [41.0] |" in text


def test_withheld() -> None:
    """A run with too many silent trials withholds the headline."""
    question = ask("a")
    silent = values.Verdict(values.Trial(question, "full"), "number", False)
    result = report.Report(verdicts=(silent,))
    text = result.markdown()
    assert "**Headline withheld:**" in text
    assert "## Accuracy" not in text
    assert json.loads(result.json())["headline"] is None


def test_json() -> None:
    """JSON carries the same numbers for machines."""
    parsed = json.loads(sample().json())
    assert parsed["health"] == 0.0 and not parsed["withheld"]
    holdout = [
        entry
        for entry in parsed["headline"]["lifts"]
        if entry["split"] == "holdout"
    ]
    assert holdout[0]["estimate"] == 5 / 8
    assert parsed["flips"][0]["before"] == "stripped"
    assert {entry["pool"] for entry in parsed["headline"]["accuracy"]} == {
        "gold",
        "synthetic",
        report.ALL,
    }
    assert len(parsed["questions"]) == 11
    assert parsed["failures"][0]["reason"] == "expected 42, found [41.0]"


def test_oracles() -> None:
    """A question counts by its oracle and gates flag, not its pool."""
    result = report.Report(
        verdicts=(),
        audits={
            "sets": report.Audit(relations=True, passed=True),
            "ranking": report.Audit(relations=True),
        },
    )
    cases = [
        ("construction", "test", True, True),
        ("authority", "test", True, True),
        ("construction", "test", False, False),
        ("metamorphic", "test", True, False),
        ("dual", "sets", True, True),
        ("dual", "sets", False, False),
        ("dual", "ranking", True, False),
        ("dual", "retail", True, False),
        ("dual", "needle", True, False),
    ]
    for oracle, family, gates, counted in cases:
        question = values.Question(
            name="q",
            text="?",
            family=family,
            judge="number",
            gold=values.Gold(kind="number", value=42, oracle=oracle),
            gates=gates,
        )
        assert result.counts(question) == counted, (oracle, family, gates)


def test_audited() -> None:
    """Audited dual gold in the synthetic pool joins the headline."""
    question = dataclasses.replace(
        ask("s", HOLDOUT),
        family="sets",
        gold=values.Gold(kind="set", value=["a"], oracle="dual"),
    )
    found = verdicts(question, "full", True) + verdicts(
        question, "stripped", False
    )
    pools = {"s": "synthetic"}
    unaudited = report.Report(tuple(found), pools=pools, resamples=10)
    assert unaudited.sections() == []
    assert "| s | synthetic | holdout | no |" in unaudited.markdown()
    audited = dataclasses.replace(
        unaudited, audits={"sets": report.Audit(relations=True, passed=True)}
    )
    assert audited.sections() == [("synthetic", HOLDOUT)]
    assert audited.accuracy("full", HOLDOUT) == 1.0
    assert "| s | synthetic | holdout | yes |" in audited.markdown()


def test_single() -> None:
    """One arm renders without lifts or flips."""
    result = report.Report(verdicts=tuple(verdicts(ask("a"), "full", True)))
    text = result.markdown()
    assert "## Lift" not in text and "## Flips" not in text
    assert "## Failures" not in text
