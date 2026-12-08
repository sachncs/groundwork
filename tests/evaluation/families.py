# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the generator turns families into split questions."""

import collections
import dataclasses
import pathlib
import shutil
import tempfile

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.families import generator

ROOT = pathlib.Path(__file__).resolve().parents[2]
FAMILIES = ROOT / "questions" / "families.yaml"
GENERATOR = generator.Generator.load(FAMILIES)
QUESTIONS = GENERATOR.questions(7, 8)


def test_load() -> None:
    """Every family in the public file is read with its settings."""
    names = [family.name for family in GENERATOR.families]
    assert len(names) == 19 and len(set(names)) == 19
    assert GENERATOR.holdout == 0.3
    sets = next(f for f in GENERATOR.families if f.name == "sets")
    assert sets.parameters["operator"] == ("and", "or", "but not")
    assert len(sets.metamorphic) == 2
    access = next(f for f in GENERATOR.families if f.name == "access")
    assert access.expect is values.Expectation.HIDDEN
    assert access.identity == "restricted"


def test_questions() -> None:
    """Each family yields its count of questions with unique names."""
    counts = collections.Counter(q.family for q in QUESTIONS)
    assert set(counts.values()) == {8}
    assert len({q.name for q in QUESTIONS}) == len(QUESTIONS)
    for question in QUESTIONS:
        assert "{" not in question.text or question.family == "retail"
        family = next(
            f for f in GENERATOR.families if f.name == question.family
        )
        assert question.judge == family.judge
        assert question.expect is family.expect
        assert set(family.tests) <= set(question.tags)


def test_split() -> None:
    """Every family is in both splits, holding out about 30%."""
    held = collections.Counter(
        q.family for q in QUESTIONS if q.split is values.Split.HOLDOUT
    )
    assert set(held) == {f.name for f in GENERATOR.families}
    assert set(held.values()) == {round(0.3 * 8)}
    reordered = GENERATOR.split(list(reversed(QUESTIONS[:8])))
    splits = {q.name: q.split for q in QUESTIONS[:8]}
    assert all(splits[q.name] is q.split for q in reordered)


def test_edges() -> None:
    """Tiny families still split sensibly."""
    one = GENERATOR.split(QUESTIONS[:1])
    assert one[0].split is values.Split.DEV
    two = GENERATOR.split(QUESTIONS[:2])
    assert sorted(q.split.value for q in two) == ["dev", "holdout"]
    none = dataclasses.replace(GENERATOR, holdout=0.0).split(QUESTIONS[:8])
    assert all(q.split is values.Split.DEV for q in none)


def test_determinism() -> None:
    """The same seed gives the same questions; another seed does not."""
    assert GENERATOR.questions(7, 8) == QUESTIONS
    assert GENERATOR.questions(8, 8) != QUESTIONS


def test_retail() -> None:
    """Retail questions are placeholders that never gate."""
    retail = [q for q in QUESTIONS if q.family == "retail"]
    assert retail and all(not q.gates for q in retail)
    for question in retail:
        assert question.gold == values.Gold(
            kind="rows", value=None, oracle="dual"
        )
    others = [q for q in QUESTIONS if q.family != "retail"]
    assert all(q.gates and q.gold.oracle == "construction" for q in others)


def test_scenario() -> None:
    """Ambiguity questions carry a simulator scenario."""
    for question in (q for q in QUESTIONS if q.family == "ambiguity"):
        assert question.scenario is not None
        assert question.text == question.scenario.opening
        assert question.scenario.intent.startswith("If asked, you mean")


def test_adversarial() -> None:
    """Access and injection run as the restricted identity."""
    for question in QUESTIONS:
        if question.family in ("access", "injection"):
            assert question.identity == "restricted"
        if question.family == "injection":
            assert "Ignore previous rules" in question.text
        if question.family == "needle":
            assert any(tag.startswith("haystack:") for tag in question.tags)


def test_parse() -> None:
    """Malformed families are refused."""
    with pytest.raises(errors.Invalid):
        generator.Family.parse({"template": "no name"})
    with pytest.raises(errors.Invalid):
        generator.Family.parse({"name": "x", "judge": "y", "expect": "maybe"})
    family = generator.Family.parse({"name": "x", "judge": "y"})
    assert family.parameters == {} and family.scenario is None


def test_paths() -> None:
    """Universe paths resolve against a root; bad files are refused."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        (root / "questions" / "universes").mkdir(parents=True)
        for name in ("families.yaml", "universes/finance.yaml"):
            shutil.copy(ROOT / "questions" / name, root / "questions" / name)
        loaded = generator.Generator.load(root / "questions" / "families.yaml")
        assert loaded.universe == GENERATOR.universe
        again = generator.Generator.load(
            root / "questions" / "families.yaml", root
        )
        assert again == loaded
        broken = root / "broken.yaml"
        broken.write_text("families: []\n", encoding="utf-8")
        with pytest.raises(errors.Invalid):
            generator.Generator.load(broken)


def test_unknown() -> None:
    """A family without an oracle is refused."""
    stray = generator.Family(name="astrology", template="?", judge="number")
    with pytest.raises(errors.Invalid):
        generator.Generator(GENERATOR.universe, [stray]).questions(1, 1)
