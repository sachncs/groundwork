# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: each mutation damages a copy of the bundle in one way."""

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.mutations import attester
from groundwork.evaluation.mutations import description
from groundwork.evaluation.mutations import join
from groundwork.evaluation.mutations import scale
from groundwork.evaluation.mutations import visibility
from tests.conformance import mutations as contract


def bundle() -> list[values.Concept]:
    """Builds a bundle with a target for every mutation.

    Returns:
        The concepts.
    """
    return [
        values.Concept(
            path="ledger/facts",
            kind="BigQuery Table",
            description="One checked value per line and period.",
            body="Values are stated in lakhs. Lakhs are 100,000 rupees.",
            links=("ledger/entities", "ledger/documents"),
            extensions={
                "x-groundwork-joins": [
                    {"target": "ledger/documents", "inferred": False},
                    {"target": "ledger/entities", "inferred": True},
                ]
            },
        ),
        values.Concept(
            path="ledger/entities",
            kind="BigQuery Table",
            description="One row per reporting entity.",
        ),
        values.Concept(
            path="metrics/pat",
            kind="Attested Computation",
            description="One row per reporting entity.",
            extensions={"attester": {"resource": "pat.attest.sql"}},
        ),
        values.Concept(
            path="glossary/salary",
            kind="Reference",
            description="Pay per employee.",
            extensions={"x-groundwork-visibility": ["group:hr"]},
        ),
    ]


def test_conformance() -> None:
    """Every mutation honours the Mutation contract."""
    for subject in (
        join.Join(),
        description.Description(),
        attester.Attester(),
        visibility.Visibility(),
        scale.Scale(),
    ):
        contract.verify(subject, bundle())


def test_join() -> None:
    """The first inferred join and its link disappear."""
    facts = join.Join().mutate(bundle())[0]
    assert facts.links == ("ledger/documents",)
    assert facts.extensions["x-groundwork-joins"] == [
        {"target": "ledger/documents", "inferred": False},
    ]
    unlinked = [
        values.Concept(
            path="a",
            kind="Reference",
            extensions={
                "x-groundwork-joins": [{"target": "b", "inferred": True}]
            },
        )
    ]
    assert (
        join.Join().mutate(unlinked)[0].extensions["x-groundwork-joins"] == []
    )
    with pytest.raises(errors.Invalid):
        join.Join().mutate(bundle()[1:])


def test_description() -> None:
    """Two concepts described differently swap descriptions."""
    mutated = description.Description().mutate(bundle())
    assert mutated[0].description == "One row per reporting entity."
    assert mutated[1].description == "One checked value per line and period."
    same = bundle()[1:3]
    with pytest.raises(errors.Invalid):
        description.Description().mutate(same)


def test_attester() -> None:
    """The metric's attester is dropped, other keys kept."""
    mutated = attester.Attester().mutate(bundle())
    assert "attester" not in mutated[2].extensions
    with pytest.raises(errors.Invalid):
        attester.Attester().mutate(bundle()[:2])


def test_visibility() -> None:
    """The hidden concept becomes visible."""
    mutated = visibility.Visibility().mutate(bundle())
    assert "x-groundwork-visibility" not in mutated[3].extensions
    with pytest.raises(errors.Invalid):
        visibility.Visibility().mutate(bundle()[:3])


def test_scale() -> None:
    """Only the first stated unit grows, keeping its capitals."""
    body = scale.Scale().mutate(bundle())[0].body
    assert body == "Values are stated in crores. Lakhs are 100,000 rupees."
    shout = [values.Concept(path="a", kind="Reference", body="IN LAKHS")]
    assert scale.Scale().mutate(shout)[0].body == "IN CRORES"
    title = [values.Concept(path="a", kind="Reference", body="Lakhs only")]
    assert scale.Scale().mutate(title)[0].body == "Crores only"
    with pytest.raises(errors.Invalid):
        scale.Scale().mutate(bundle()[1:])
