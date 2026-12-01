# Copyright 2026 The Groundwork Authors. All rights reserved.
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
    target: staging
  synthetic: {families: questions/families.yaml, audit: 0.2}
agents:
  subject: {provider: gemini, model: gemini-x}
  simulator: {provider: gemini, model: gemini-x}
  adversary: {provider: claude, model: claude-x}
  synthesizer: {provider: gemini, model: gemini-x}
  solver: {provider: claude, model: claude-x}
  triage: {provider: gemini, model: gemini-x}
runner:
  kind: cloud
  parallel: 50
  limits: {bytes: 1073741824, rows: 50}
  budget: 200
mutations: [join, description, attester, visibility, scale]
gates: {holdout: bootstrap, access: strict, refusal: {accuracy: 0.9, wrong: 0.1}}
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
    assert loaded.pools["adversarial"].target == "staging"
    assert loaded.pools["synthetic"].audit == 0.2
    assert loaded.agents["solver"] == plan.Agent("claude", "claude-x")
    assert loaded.runner.kind == "cloud"
    assert loaded.runner.limits.bytes == 1073741824
    assert loaded.runner.limits.rows == 50
    assert loaded.runner.budget == 200.0
    assert loaded.mutations[0] == "join"
    assert loaded.gates.refusal == plan.Abstention(0.9, 0.1)


def test_defaults() -> None:
    """Only the arms are required; the rest has safe defaults."""
    loaded = plan.parse("arms: [full]")
    assert loaded == plan.Plan(arms=("full",))
    assert loaded.runs == 3
    assert loaded.runner == plan.Runner()
    assert loaded.gates == plan.Gates()


@pytest.mark.parametrize(
    "source",
    [
        "arms: [full]\nrun: 3",
        "arms: [full]\npools: {gold: {paths: x}}",
        "arms: [full]\npools: {gold: {families: x}}",
        "arms: [full]\npools: {real: {path: x}}",
        "arms: [full]\nagents: {judge: {provider: a, model: b}}",
        "arms: [full]\nagents: {subject: {provider: a, model: b, heat: 1}}",
        "arms: [full]\nrunner: {limits: {window: 3}}",
        "arms: [full]\nrunner: {cores: 3}",
        "arms: [full]\ngates: {refusal: {recall: 0.9}}",
        "arms: [full]\ngates: {speed: fast}",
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
        "arms: [full]\npools: {synthetic: {audit: 2}}",
        "arms: [full]\npools: {synthetic: {audit: high}}",
        "arms: [full]\npools: {adversarial: {count: -1}}",
        "arms: [full]\nagents: {subject: {provider: a}}",
        "arms: [full]\nrunner: {kind: lambda}",
        "arms: [full]\nrunner: {parallel: 0}",
        "arms: [full]\nrunner: {limits: {bytes: 0}}",
        "arms: [full]\nrunner: {budget: PENDING}",
        "arms: [full]\nrunner: {budget: true}",
        "arms: [full]\ngates: {holdout: 1}",
    ],
)
def test_invalid(source: str) -> None:
    """Malformed plans are rejected, never half-read.

    Args:
        source: A plan with one malformed value.
    """
    with pytest.raises(errors.Invalid):
        plan.parse(source)


def test_solver() -> None:
    """The solver may not share the synthesizer's model."""
    source = (
        "arms: [full]\nagents:\n"
        "  synthesizer: {provider: gemini, model: gemini-x}\n"
        "  solver: {provider: gemini, model: gemini-x}\n"
    )
    with pytest.raises(errors.Invalid, match="solver"):
        plan.parse(source)
