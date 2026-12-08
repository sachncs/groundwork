# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the attestation judge."""

from groundwork.core import values
from groundwork.evaluation.judges import attestation
from tests.conformance import judges
from tests.evaluation.judges import trial


def attested(statement: str, passed: bool) -> values.Answer:
    """Builds an answer carrying one attester receipt.

    Args:
        statement: The attester receipt's statement.
        passed: Whether the attester passed.

    Returns:
        The answer.
    """
    receipt = values.Receipt(
        source=attestation.SOURCE, statement=statement, rows=((passed,),)
    )
    return values.Answer(text="PAT was 5.", receipts=(receipt,))


def test_conformance() -> None:
    """A passing attester for the gold metric passes; failing fails."""
    judges.verify(
        attestation.Attestation(),
        trial("attestation", "metrics/pat"),
        attested("metrics/pat entity=X", True),
        attested("metrics/pat entity=X", False),
    )


def test_reasons() -> None:
    """The reason tells a failed attester from a missing one."""
    subject = attestation.Attestation()
    gold = trial("attestation", "metrics/pat")
    assert (
        subject.rule(gold, attested("metrics/pat", False)).reason
        == "the attester for metrics/pat failed"
    )
    assert (
        subject.rule(gold, attested("metrics/ebitda", True)).reason
        == "no attester ran for metrics/pat"
    )
    assert subject.rule(gold, values.Answer(text="5")).reason == (
        "no attester ran for metrics/pat"
    )


def test_any() -> None:
    """Without a metric path in the gold, any passing attester does."""
    verdict = attestation.Attestation().rule(
        trial("attestation", None), attested("metrics/ebitda", True)
    )
    assert verdict.passed
    assert verdict.reason == "the attester for the metric passed"
