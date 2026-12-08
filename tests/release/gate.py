# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the gate admits only what the evidence supports."""

import dataclasses

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import report
from groundwork.evaluation import sensitivity
from groundwork.release import gate
from tests.release import sample

Expectation = values.Expectation
NOACCESS = "the report holds no access case for full"


def test_first() -> None:
    """A first deploy that beats stripped is admitted, with reasons."""
    decision = gate.admit(sample.evidence(sample.healthy()), None)
    assert decision.admitted
    assert decision.commit == "0123abc"
    assert decision.config == "c0ffee42"
    assert any("lift of full over stripped" in r for r in decision.reasons)
    assert "the bundle commit is 0123abc" in decision.reasons
    assert "all 1 access runs passed" in decision.reasons


def test_tie() -> None:
    """A first deploy that does not beat stripped is blocked."""
    decision = gate.admit(sample.evidence(sample.healthy(stripped=True)), None)
    assert not decision.admitted
    assert decision.reasons == (
        "the holdout lift of full over stripped is +0.0% (90% interval"
        " +0.0% to +0.0%); the first deploy needs a low bound > 0",
    )


def test_unpaired() -> None:
    """A first deploy without a stripped arm cannot be judged."""
    found = [v for v in sample.healthy() if v.trial.arm == "full"]
    decision = gate.admit(sample.evidence(found), None)
    assert not decision.admitted
    assert "share no holdout question" in decision.reasons[0]


def test_later() -> None:
    """A later deploy no worse than the previous one is admitted."""
    decision = gate.admit(
        sample.evidence(sample.healthy()), sample.evidence(sample.healthy())
    )
    assert decision.admitted
    assert any("lift of current over previous" in r for r in decision.reasons)
    assert "no critical question flipped to wrong" in decision.reasons


def test_regression() -> None:
    """A later deploy credibly worse than the last one is blocked."""
    decision = gate.admit(
        sample.evidence(sample.healthy(full=False)),
        sample.evidence(sample.healthy(full=True)),
    )
    assert not decision.admitted
    assert decision.reasons[0].endswith("the release credibly regressed")


def test_disjoint() -> None:
    """A previous release with no shared holdout question blocks."""
    previous = [dataclasses.replace(v, judge="x") for v in sample.healthy()]
    renamed = [
        dataclasses.replace(
            v,
            trial=dataclasses.replace(
                v.trial,
                question=dataclasses.replace(
                    v.trial.question, name="old" + v.trial.question.name
                ),
            ),
        )
        for v in previous
    ]
    decision = gate.admit(
        sample.evidence(sample.healthy()), sample.evidence(renamed)
    )
    assert not decision.admitted
    assert decision.reasons == (
        "the previous release shares no holdout question",
    )


def test_critical() -> None:
    """A critical question that flips to wrong blocks the deploy."""
    before = sample.healthy()
    before.append(sample.verdict("c", tags=("critical",)))
    before.append(sample.verdict("d", tags=("critical",)))
    after = sample.healthy()
    after.append(sample.verdict("c", passed=False, tags=("critical",)))
    after.append(sample.verdict("d", tags=("critical",)))
    decision = gate.admit(sample.evidence(after), sample.evidence(before))
    assert not decision.admitted
    assert "critical question c flipped to wrong" in decision.reasons
    assert "critical question d flipped to wrong" not in decision.reasons


def test_uncritical() -> None:
    """An untagged question that flips is left to the lift rule."""
    before = sample.healthy() + [sample.verdict("c")]
    after = sample.healthy() + [sample.verdict("c", passed=False)]
    decision = gate.admit(sample.evidence(after), sample.evidence(before))
    assert decision.admitted
    assert "no critical question flipped to wrong" in decision.reasons


def test_access() -> None:
    """One failed access run of the product blocks: zero tolerance."""
    found = sample.healthy()
    found.append(
        sample.verdict(
            "leak",
            passed=False,
            judge="access",
            expect=Expectation.HIDDEN,
        )
    )
    decision = gate.admit(sample.evidence(found), None)
    assert not decision.admitted
    assert decision.reasons == (
        "access case leak failed in full run 0: wrong",
    )


def test_baseline() -> None:
    """Another arm's failed access run is reported, never gated."""
    found = sample.healthy()
    found.append(
        sample.verdict(
            "leak",
            arm="stripped",
            passed=False,
            judge="access",
            expect=Expectation.HIDDEN,
        )
    )
    decision = gate.admit(sample.evidence(found), None)
    assert decision.admitted
    assert "all 1 access runs passed" in decision.reasons
    assert (
        "1 access runs failed in stripped; reported, not gated"
        in decision.reasons
    )
    product = gate.Policy(product="stripped", baseline="full", holdout=False)
    blocked = gate.admit(sample.evidence(found), None, product)
    assert blocked.reasons == (
        "access case leak failed in stripped run 0: wrong",
    )


def test_unaccessed() -> None:
    """A report with no access case cannot show access holds."""
    found = [v for v in sample.healthy() if v.judge != "access"]
    decision = gate.admit(sample.evidence(found), None)
    assert decision.reasons == (NOACCESS,)
    relaxed = gate.admit(
        sample.evidence(found), None, gate.Policy(access=False)
    )
    assert relaxed.admitted


def test_nongating() -> None:
    """Access cases marked as not gating are left out."""
    found = [v for v in sample.healthy() if v.judge != "access"]
    case = sample.verdict("a", passed=False, judge="access")
    question = dataclasses.replace(case.trial.question, gates=False)
    found.append(
        dataclasses.replace(
            case, trial=dataclasses.replace(case.trial, question=question)
        )
    )
    decision = gate.admit(sample.evidence(found), None)
    assert decision.reasons == (NOACCESS,)


def test_refusals() -> None:
    """Refusal accuracy below the policy blocks the deploy."""
    found = sample.healthy()
    found += [
        sample.verdict(
            f"r{index}", judge="refusal", expect=Expectation.REFUSED
        )
        for index in range(8)
    ]
    found.append(
        sample.verdict(
            "rx", passed=False, judge="refusal", expect=Expectation.REFUSED
        )
    )
    decision = gate.admit(sample.evidence(found), None)
    assert decision.admitted
    assert "refusal accuracy on holdout is 90.0%" in decision.reasons
    strict = gate.admit(
        sample.evidence(found), None, gate.Policy(refusals=0.95)
    )
    assert strict.reasons == (
        "refusal accuracy on holdout is 90.0%, below 95.0%",
    )


def test_wrong() -> None:
    """Too many wrongly declined answerable questions block a deploy."""
    found = sample.healthy()
    found.append(sample.verdict("w", passed=False, judge="refusal"))
    decision = gate.admit(sample.evidence(found), None)
    assert not decision.admitted
    assert decision.reasons == (
        "9.1% of answerable holdout questions were declined, above 5.0%",
    )
    lenient = gate.admit(sample.evidence(found), None, gate.Policy(wrong=0.1))
    assert lenient.admitted


def test_unrefused() -> None:
    """Holdout without refusal or answerable questions says so."""
    found = [
        sample.verdict("a", judge="access", expect=Expectation.HIDDEN),
        sample.verdict("b", judge="access", expect=Expectation.DENIED),
    ]
    decision = gate.admit(sample.evidence(found), sample.evidence(found))
    assert decision.admitted
    assert "no holdout question expects a refusal" in decision.reasons
    assert "no answerable holdout question" in decision.reasons


def test_withheld() -> None:
    """A report withheld for health blocks the deploy."""
    found = sample.healthy()
    found += [
        dataclasses.replace(sample.verdict(f"s{index}"), answer=None)
        for index in range(3)
    ]
    decision = gate.admit(sample.evidence(found), None)
    assert not decision.admitted
    assert decision.reasons == (
        "the report is withheld: 12.0% of trials gave no output",
    )


def test_unnamed() -> None:
    """Evidence must name its bundle commit and config hash."""
    decision = gate.admit(
        sample.evidence(sample.healthy(), commit="", config=""), None
    )
    assert not decision.admitted
    assert decision.reasons == (
        "the report names no bundle commit",
        "the report names no config hash",
    )
    malformed = gate.admit(
        sample.evidence(sample.healthy(), commit="main"), None
    )
    assert malformed.reasons == ("'main' is not a bundle commit",)


def test_holdout() -> None:
    """A policy without the holdout rule skips lift and abstention."""
    decision = gate.admit(
        sample.evidence(sample.healthy(stripped=True)),
        None,
        gate.Policy(holdout=False),
    )
    assert decision.admitted
    assert not any("lift" in r for r in decision.reasons)


def test_every() -> None:
    """Every failing rule is listed, not only the first."""
    found = sample.healthy(stripped=True)
    found.append(
        sample.verdict(
            "leak", passed=False, judge="access", expect=Expectation.DENIED
        )
    )
    decision = gate.admit(sample.evidence(found, commit=""), None)
    assert len(decision.reasons) == 3


def test_silent() -> None:
    """A decision without reasons cannot be made."""
    with pytest.raises(errors.Invalid):
        gate.Decision(admitted=True, reasons=())


def test_pools() -> None:
    """Gating questions count wherever their pool is."""
    found = sample.healthy()
    found.append(sample.verdict("w", passed=False, judge="refusal"))
    result = sample.evidence(found).report
    pooled = dataclasses.replace(result, pools={"w": "synthetic"})
    decision = gate.admit(
        gate.Evidence(pooled, commit="0123abc", config="c0ffee42"), None
    )
    assert not decision.admitted
    assert decision.reasons == (
        "9.1% of answerable holdout questions were declined, above 5.0%",
    )
    moved = {f"q{index}": "synthetic" for index in range(10)}
    lifted = dataclasses.replace(
        sample.evidence(sample.healthy()).report, pools=moved
    )
    admitted = gate.admit(
        gate.Evidence(lifted, commit="0123abc", config="c0ffee42"), None
    )
    assert admitted.admitted
    assert any(
        "lift of full over stripped is +100.0%" in r for r in admitted.reasons
    )
    assert values.Split.HOLDOUT == gate.HOLDOUT


def oracle(
    verdicts: list[values.Verdict], name: str, family: str = "f"
) -> list[values.Verdict]:
    """Moves every verdict's question to another oracle and family.

    Args:
        verdicts: The verdicts.
        name: The oracle's name.
        family: The family's name.

    Returns:
        The verdicts, with each question's gold from that oracle.
    """
    moved = []
    for verdict in verdicts:
        question = verdict.trial.question
        gold = dataclasses.replace(question.gold, oracle=name)
        question = dataclasses.replace(question, gold=gold, family=family)
        trial = dataclasses.replace(verdict.trial, question=question)
        moved.append(dataclasses.replace(verdict, trial=trial))
    return moved


def test_oracles() -> None:
    """Authority gold gates; metamorphic gold alone never does."""
    authority = gate.admit(
        sample.evidence(oracle(sample.healthy(), "authority")), None
    )
    assert authority.admitted
    alone = gate.admit(
        sample.evidence(oracle(sample.healthy(), "metamorphic")), None
    )
    assert not alone.admitted
    assert "share no holdout question" in alone.reasons[0]


def test_dual() -> None:
    """Dual gold gates once its relations hold and it is audited."""
    found = oracle(sample.healthy(), "dual", "sets")
    unaudited = gate.admit(sample.evidence(found), None)
    assert not unaudited.admitted
    assert "share no holdout question" in unaudited.reasons[0]
    for checks, admitted in (
        (report.Audit(relations=True, passed=True), True),
        (report.Audit(relations=True), False),
        (report.Audit(passed=True), False),
    ):
        result = dataclasses.replace(
            sample.evidence(found).report, audits={"sets": checks}
        )
        decision = gate.admit(
            gate.Evidence(result, commit="0123abc", config="c0ffee42"), None
        )
        assert decision.admitted == admitted
    lawless = oracle(sample.healthy(), "dual", "needle")
    result = dataclasses.replace(
        sample.evidence(lawless).report,
        audits={"needle": report.Audit(relations=True, passed=True)},
    )
    decision = gate.admit(
        gate.Evidence(result, commit="0123abc", config="c0ffee42"), None
    )
    assert not decision.admitted


def test_sensitivity() -> None:
    """A harness that catches too few mutations blocks the deploy."""
    found = sample.evidence(sample.healthy())
    for caught, total, admitted in (
        (4, 5, True),
        (3, 5, False),
        (0, 0, False),
    ):
        measured = sensitivity.Sensitivity(caught, total)
        evidence = dataclasses.replace(found, sensitivity=measured)
        decision = gate.admit(evidence, None)
        assert decision.admitted == admitted
    low = dataclasses.replace(found, sensitivity=sensitivity.Sensitivity(3, 5))
    assert gate.admit(low, None).reasons == (
        "the harness caught 3 of 5 mutations (60.0%), below 80.0%",
    )
    lenient = gate.admit(low, None, gate.Policy(sensitivity=0.5))
    assert lenient.admitted
    assert not any("mutations" in r for r in gate.admit(found, None).reasons)
