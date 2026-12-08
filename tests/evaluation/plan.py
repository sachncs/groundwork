# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: reading evaluation plans from YAML."""

import pathlib
import tempfile

import pytest

from groundwork.core import errors
from groundwork.evaluation import plan

FULL = """
arms: [full, stripped, managed]
runs: 3
pools:
  gold: {path: questions/real.yaml}
  adversarial:
    adversaries: [intruder, injection, absence, needle]
    count: 25
  synthetic: {families: questions/families.yaml}
runner:
  kind: cloud
  parallel: 50
mutations: [join, description, attester, visibility, scale]
"""


def test_load() -> None:
    """A complete plan file loads into every section."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "plan.yaml"
        path.write_text(FULL, encoding="utf-8")
        loaded = plan.load(path)
    assert loaded.arms == ("full", "stripped", "managed")
    assert loaded.pools["gold"] == plan.Pool(path="questions/real.yaml")
    assert loaded.pools["adversarial"].adversaries[-1] == "needle"
    assert loaded.pools["adversarial"].count == 25
    assert loaded.pools["synthetic"].families == "questions/families.yaml"
    assert loaded.runner == plan.Runner(kind="cloud", parallel=50)
    assert loaded.mutations[0] == "join"


def test_defaults() -> None:
    """Only the arms are required; the rest has safe defaults."""
    loaded = plan.parse("arms: [full]")
    assert loaded == plan.Plan(arms=("full",))
    assert loaded.runs == 3
    assert loaded.runner == plan.Runner()
    assert not loaded.mutations


@pytest.mark.parametrize(
    "source",
    [
        "arms: [full]\nrun: 3",
        "arms: [full]\npools: {gold: {paths: x}}",
        "arms: [full]\npools: {gold: {families: x}}",
        "arms: [full]\npools: {real: {path: x}}",
        "arms: [full]\npools: {adversarial: {target: staging}}",
        "arms: [full]\npools: {synthetic: {audit: 0.1}}",
        "arms: [full]\nagents: {subject: {provider: a, model: b}}",
        "arms: [full]\nrunner: {limits: {rows: 3}}",
        "arms: [full]\nrunner: {budget: 50}",
        "arms: [full]\nrunner: {cores: 3}",
        "arms: [full]\ngates: {holdout: bootstrap}",
    ],
)
def test_unknown(source: str) -> None:
    """Every unknown key, however deep, is an error.

    Args:
        source: A plan with one unknown key.
    """
    with pytest.raises(errors.Invalid, match="unknown"):
        plan.parse(source)


@pytest.mark.parametrize(
    "source",
    [
        "[full]",
        "arms: [",
        "runs: 3",
        "arms: full",
        "arms: [full, 3]",
        "arms: [full]\nruns: 0",
        "arms: [full]\nruns: true",
        "arms: [full]\npools: [gold]",
        "arms: [full]\npools: {gold: {path: 3}}",
        "arms: [full]\npools: {adversarial: {count: -1}}",
        "arms: [full]\npools: {synthetic: {families: 3}}",
        "arms: [full]\nrunner: {kind: lambda}",
        "arms: [full]\nrunner: {parallel: 0}",
        "arms: [full]\nmutations: scale",
    ],
)
def test_invalid(source: str) -> None:
    """Malformed plans are rejected, never half-read.

    Args:
        source: A plan with one malformed value.
    """
    with pytest.raises(errors.Invalid):
        plan.parse(source)
