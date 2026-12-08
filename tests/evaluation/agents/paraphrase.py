# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: paraphrases keep every protected term and add no number."""

from groundwork.core import values
from groundwork.evaluation.agents import paraphrase
from groundwork.evaluation.families import generator
from groundwork.evaluation.families import universe
from tests.evaluation.agents import Writer
from tests.evaluation.agents import fixed

QUESTION = values.Question(
    name="needle-7-0",
    text="What was PAT for Acme Holdings in Q2 FY2025?",
    family="needle",
    judge="number",
    gold=values.Gold(kind="number", value=1200.0, tolerance=0.5),
    split=values.Split.HOLDOUT,
    tags=("needle",),
)
TERMS = ("PAT", "Acme Holdings", "Q2 FY2025")


def reword(*variants: str) -> paraphrase.Variants:
    """Has a fake writer propose variants of the question.

    Args:
        *variants: The variants the writer proposes.

    Returns:
        What the paraphraser kept and rejected.
    """
    author = Writer("gemini-x", fixed({"variants": list(variants)}))
    found = paraphrase.Paraphraser(author).variants(QUESTION, 3, TERMS)
    assert all(term in author.prompts[0] for term in TERMS)
    return found


def test_kept() -> None:
    """A good variant keeps the gold, judge, split and expectation."""
    found = reword("For Acme Holdings, how much PAT was there in Q2 FY2025?")
    assert not found.rejected
    (variant,) = found.kept
    assert variant.name == "needle-7-0-p1"
    assert variant.text.startswith("For Acme Holdings")
    assert variant.gold == QUESTION.gold
    assert (variant.judge, variant.expect) == (QUESTION.judge, QUESTION.expect)
    assert variant.split is values.Split.HOLDOUT
    assert variant.tags == ("needle", "paraphrase")


def test_rejected() -> None:
    """Dropping an entity or adding a number is refused and counted."""
    found = reword(
        "What was PAT for Acme in Q2 FY2025?",
        "What was PAT for Acme Holdings in Q2 FY2025, in crores?",
        "What was PAT for Acme Holdings in Q2 FY2025 and Q3 FY2026?",
        "what was PAT for Acme Holdings in Q2 FY2025",
        "",
    )
    assert not found.kept
    reasons = [rejection.reason for rejection in found.rejected]
    assert reasons == [
        "drops Acme Holdings",
        "adds crores",
        "adds 2026, 3",
        "repeats the original",
        "is empty",
    ]
    assert {r.question for r in found.rejected} == {"needle-7-0"}


def test_limits() -> None:
    """Repeats and extras beyond the count are refused, not dropped."""
    good = [
        f"In Q2 FY2025, {verb} PAT did Acme Holdings report?"
        for verb in ("what", "which", "how much", "what figure for")
    ]
    found = reword(good[0], good[0].upper(), *good[1:])
    assert [v.name[-2:] for v in found.kept] == ["p1", "p2", "p3"]
    reasons = [rejection.reason for rejection in found.rejected]
    assert reasons[0] == "drops Acme Holdings"
    assert reasons[-1] == "exceeds the 3 asked for"
    again = reword(good[0], good[0] + "!")
    assert again.rejected[0].reason == "repeats another variant"


def test_malformed() -> None:
    """A malformed reply is one counted rejection."""
    author = Writer("gemini-x", fixed("no json"))
    found = paraphrase.Paraphraser(author).variants(QUESTION, 2, TERMS)
    assert not found.kept
    assert found.rejected[0].reason.startswith("malformed")
    listless = Writer("gemini-x", fixed({"variants": "one"}))
    found = paraphrase.Paraphraser(listless).variants(QUESTION, 2)
    assert len(found.rejected) == 1
    assert not paraphrase.Paraphraser(author).variants(QUESTION, 0).rejected


def test_generator() -> None:
    """Templated questions gain variants in their own split."""

    def reply(prompt: str) -> object:
        """Keeps the question once and adds a year once.

        Args:
            prompt: The paraphraser's prompt.

        Returns:
            Two variants: a fronted one and one with a new year.
        """
        text = prompt.split("Question: ")[1].splitlines()[0]
        return {"variants": [f"Please tell me: {text}", f"{text} And 1999?"]}

    families = [
        generator.Family(
            name="needle",
            template="What was {line} for {entity}?",
            judge="number",
        ),
        generator.Family(
            name="ambiguity",
            template="",
            judge="number",
            scenario=values.Scenario("PAT for {parent}?", "{intent}"),
        ),
    ]
    author = Writer("gemini-x", reply)
    made = generator.Generator(
        universe.Universe(decoys=0),
        families,
        paraphrases=2,
        paraphraser=paraphrase.Paraphraser(author),
    )
    found = made.generate(7, 4)
    originals = [q for q in found.questions if "paraphrase" not in q.tags]
    variants = [q for q in found.questions if "paraphrase" in q.tags]
    assert len(originals) == 8 and len(variants) == 4
    assert len(author.prompts) == 4
    splits = {q.name: q.split for q in originals}
    for variant in variants:
        assert variant.text.startswith("Please tell me: ")
        assert variant.split is splits[variant.name.removesuffix("-p1")]
    assert [r.reason for r in found.rejected] == ["adds 1999"] * 4
    assert generator.Generator(
        universe.Universe(decoys=0), families
    ).questions(7, 4) == tuple(originals)
