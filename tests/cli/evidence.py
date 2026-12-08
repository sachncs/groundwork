# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: evidence is written and read back for the gate."""

import dataclasses
import decimal
import json
import pathlib
import tempfile

import pytest

from groundwork.cli import evidence
from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import report
from groundwork.evaluation import sensitivity
from groundwork.release import gate
from tests.cli import fakes


def rich() -> gate.Evidence:
    """Builds evidence with every optional field set.

    Returns:
        One verdict with a scenario, receipts and tags, one without
        an answer, in two pools.
    """
    question = values.Question(
        name="q",
        text="PAT?",
        family="ambiguity",
        judge="number",
        gold=values.Gold(kind="number", value=1.5, tolerance=0.1),
        expect=values.Expectation.ANSWERED,
        split=values.Split.HOLDOUT,
        identity="restricted",
        tags=("critical",),
        scenario=values.Scenario(opening="PAT?", intent="consolidated"),
        gates=False,
    )
    receipt = values.Receipt(
        source="ledger",
        statement="SELECT 1.5",
        job="j",
        bytes=10,
        columns=("value",),
        rows=((decimal.Decimal("1.5"),),),
    )
    answer = values.Answer(
        text="1.5",
        numbers=(1.5,),
        receipts=(receipt,),
        concepts=("metrics/pat",),
        statement="SELECT 1.5",
    )
    trial = values.Trial(question, "full", run=2, seed=9)
    other = values.Trial(
        values.Question(
            name="r",
            text="?",
            family="f",
            judge="refusal",
            gold=values.Gold(kind="outcome", value=None),
            expect=values.Expectation.REFUSED,
        ),
        "stripped",
    )
    verdicts = (
        values.Verdict(trial, "number", True, "found 1.5", answer),
        values.Verdict(other, "refusal", False, "TimeoutError"),
    )
    result = report.Report(
        verdicts,
        pools={"q": "gold", "r": "adversarial"},
        trials=(trial, other),
        seed=3,
        resamples=50,
        audits={"ambiguity": report.Audit(relations=True, passed=False)},
    )
    measured = sensitivity.Sensitivity(
        caught=1, total=2, detail={"scale": "caught", "join": "missed"}
    )
    return gate.Evidence(result, fakes.COMMIT, "c0ffee42", measured)


def test_roundtrip() -> None:
    """Everything the gate and evolve read survives the file."""
    kept = rich()
    back = evidence.parse(evidence.dump(kept))
    assert (back.commit, back.config) == (kept.commit, kept.config)
    result = back.report
    assert (result.seed, result.resamples) == (3, 50)
    assert result.pools == kept.report.pools
    assert result.trials == kept.report.trials
    first, second = result.verdicts
    assert first.trial == kept.report.verdicts[0].trial
    assert first.answer is not None
    assert first.answer.receipts[0].rows == (("1.5",),)
    assert first.answer.concepts == ("metrics/pat",)
    assert second.answer is None and not second.passed
    assert result.markdown() == kept.report.markdown()
    assert result.audits == kept.report.audits
    assert back.sensitivity == kept.sensitivity
    assert back.sensitivity is not None and back.sensitivity.ratio == 0.5


def test_unmeasured() -> None:
    """Evidence without audits or a self-test reads back without them.

    Older evidence holds neither key at all.
    """
    kept = dataclasses.replace(rich(), sensitivity=None)
    back = evidence.parse(evidence.dump(kept))
    assert back.sensitivity is None
    fields = json.loads(evidence.dump(kept))
    del fields["audits"], fields["sensitivity"]
    older = evidence.parse(json.dumps(fields))
    assert older.report.audits == {} and older.sensitivity is None


def test_folder() -> None:
    """A run folder is read through the evidence file it holds."""
    with tempfile.TemporaryDirectory() as name:
        folder = pathlib.Path(name)
        (folder / evidence.NAME).write_text(evidence.dump(rich()), "utf-8")
        assert evidence.read(folder).commit == fakes.COMMIT
        assert evidence.read(folder / evidence.NAME).config == "c0ffee42"
        with pytest.raises(errors.Invalid):
            evidence.read(folder / "missing.json")


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"version": 2}),
        json.dumps({"version": 1, "commit": "x"}),
        json.dumps(
            {
                "version": 1,
                "commit": "x",
                "config": "y",
                "seed": 0,
                "resamples": 1,
                "pools": {},
                "trials": [],
                "verdicts": [{"trial": []}],
            }
        ),
    ],
)
def test_malformed(text: str) -> None:
    """Anything but evidence is refused as invalid.

    Args:
        text: The file's text.
    """
    with pytest.raises(errors.Invalid, match="evidence"):
        evidence.parse(text)
