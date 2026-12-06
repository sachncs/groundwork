# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: running the bridge evaluation over the tiny shop corpus."""

import dataclasses
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import harness
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves
from tests.evaluation import bridge

OPTIONS = harness.Options(
    haystack=True, scales=(1,), replay=True, resamples=50
)


@pytest.fixture(name="result", scope="module")
def fixture() -> Iterator[harness.Result]:
    """Runs every arm, condition, haystack and replay once.

    Yields:
        The result.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        yield harness.run(found, OPTIONS, folder / "work")


def labels(result: harness.Result, mode: str) -> dict[str, str]:
    """Reads the bridge arm's novelty labels under one condition.

    Args:
        result: The result.
        mode: The condition.

    Returns:
        Each question's label, by id.
    """
    return {
        trial.name: trial.novelty
        for trial in result.trials
        if trial.mode == mode and trial.arm == "bridge"
    }


def test_trials(result: harness.Result) -> None:
    """Every sound question is scored per arm and condition.

    Args:
        result: The result.
    """
    assert len(result.trials) == 3 * 3 * 3
    assert {entry.record.name for entry in result.noisy} == {"t3", "t4"}
    assert set(result.overlaps) == {
        ("shop", "t1"),
        ("shop", "t2"),
        ("shop", "t5"),
    }
    assert not result.failures
    assert not result.skipped


def test_novelty(result: harness.Result) -> None:
    """Novelty is told against the history each bundle was built from.

    Args:
        result: The result.
    """
    assert labels(result, "full") == {
        "t1": "near",
        "t2": "novel",
        "t5": "near",
    }
    assert set(labels(result, "none").values()) == {"novel"}
    assert set(labels(result, "ablated").values()) == {"novel"}
    own = {trial.name: trial.intrinsic for trial in result.trials}
    assert own == labels(result, "full")


def test_extras(result: harness.Result) -> None:
    """The haystack and replay run once per arm, kind and scale.

    Args:
        result: The result.
    """
    assert len(result.straws) == 3 * 2
    assert all(len(straw.recalls) == 3 for straw in result.straws)
    assert [outcome.kind for _, outcome in result.outcomes] == [
        "rename",
        "drop",
        "remap",
    ]


def test_subset() -> None:
    """Ablation drops exactly the near past queries."""
    history = [
        corpus.Record(name, "shop", "?", "history", "SELECT 1")
        for name in ("a", "b", "c")
    ]
    near = novelty.Overlap(near=("b",))
    assert not harness.subset("none", history, near)
    assert harness.subset("full", history, near) == tuple(history)
    assert [
        record.name for record in harness.subset("ablated", history, near)
    ] == ["a", "c"]


def test_refused() -> None:
    """Unknown arms and conditions are refused before any build."""
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        for options in (
            harness.Options(arms=("everything",)),
            harness.Options(modes=("partial",)),
        ):
            with pytest.raises(errors.Invalid):
                harness.run(found, options, folder / "work")
        only = harness.run(
            found,
            harness.Options(arms=("table",), modes=("none",), databases=()),
            folder / "work",
        )
        assert {trial.arm for trial in only.trials} == {"table"}
        with pytest.raises(errors.Invalid):
            harness.run(
                found, harness.Options(databases=("absent",)), folder / "w"
            )


def gathered(
    scene: harness.Scene, store: shelves.Shelves, leak: bool = False
) -> str:
    """Gathers the harness arm's context for every held-out question.

    Args:
        scene: The shop, its gold settled.
        store: Where bundles are built.
        leak: True to hand every build t5's revealed SQL and hint as
            history, as a broken build path would.

    Returns:
        The text of every note, prompt and step the harness arm
        gathers under the ablated condition, at both budgets.
    """
    texts = []
    for settled in scene.sound + scene.noisy:
        overlap = scene.overlaps.get(settled.record.name, novelty.Overlap())
        records = harness.subset(harness.ABLATED, scene.history, overlap)
        if leak:
            records += tuple(
                dataclasses.replace(entry.record, split=corpus.HISTORY)
                for entry in scene.sound
                if entry.record.name == "t5"
            )
        shelf = store.shelf(scene.file, shelves.HARNESS, records)
        question = settled.record.question
        for budget in scoring.BUDGETS:
            found = scoring.loop(shelf).gather(question, budget)
            texts += [note.text for note in found.notes]
            for step in found.steps:
                texts += [step.given, *step.found]
            shown = context.gather(
                context.HARNESS, question, "", shelf, budget=budget
            )
            texts.append(shown.prompt(question))
    return "\n".join(texts)


def test_sealed() -> None:
    """No held-out SQL or hint reaches the harness arm under ablation.

    The scorer reveals every held-out question first, as a run does,
    and the harness arm then gathers for each one from the very
    bundle the bridge arm builds without its near past queries. The
    marker held-out SQL and hints carry appears nowhere in what it
    gathers; handed to a build as history, it would.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        scene = harness.stage(found, "shop")
        assert any(
            bridge.CANARY in entry.record.sql + entry.record.evidence
            for entry in scene.sound
        )
        text = gathered(scene, shelves.Shelves(folder / "shelves"))
        assert text and bridge.CANARY not in text
        for entry in scene.sound + scene.noisy:
            assert entry.record.sql not in text
            if entry.record.evidence:
                assert entry.record.evidence not in text
        leaked = gathered(scene, shelves.Shelves(folder / "leaked"), True)
        assert bridge.CANARY in leaked
