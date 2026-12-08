# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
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
from groundwork.evaluation.bridge import haystack
from groundwork.evaluation.bridge import novelty
from groundwork.evaluation.bridge import outline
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


def test_decoys() -> None:
    """A whole run scores among decoys, its schema in the budget.

    Questions that mine the same history are scored together and
    their bundle let go, yet the trials keep their order.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        options = harness.Options(
            modes=("ablated", "full"),
            resamples=50,
            budgets=(60, 200),
            schema=outline.FOUND,
            decoys=haystack.SYNONYM,
            scale=2,
        )
        result = harness.run(found, options, folder / "work")
        assert [
            (name, copy.kind, copy.injected, copy.real)
            for name, copy in result.copies
        ] == [("shop", "synonym", 18, 9)]
        assert [
            (trial.mode, trial.name, trial.arm) for trial in result.trials
        ] == [
            (mode, name, arm)
            for mode in ("ablated", "full")
            for name in ("t1", "t2", "t5")
            for arm in shelves.ARMS
        ]
        for trial in result.trials:
            assert len(trial.score.budget) == 2
            assert all(
                spent <= limit
                for spent, limit in zip(trial.score.spent, (60, 200))
            )
        held = sorted(
            path.name for path in (folder / "work/shelves").iterdir()
        )
        assert len(held) == 1
        plain = harness.run(
            found,
            dataclasses.replace(options, decoys="", schema=outline.FULL),
            folder / "plain",
        )
        assert not plain.copies


def test_checked() -> None:
    """Options no run can honour are refused before any build."""
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        for options in (
            harness.Options(schema="some"),
            harness.Options(decoys="noise"),
            harness.Options(decoys="stale", scale=0),
            harness.Options(budgets=()),
            harness.Options(budgets=(0, 100)),
        ):
            with pytest.raises(errors.Invalid):
                harness.run(found, options, folder / "work")
        assert not (folder / "work").exists()


def reached(scene: harness.Scene, store: shelves.Shelves) -> str:
    """Gathers every arm's found-schema context among decoys.

    Args:
        scene: The shop, its gold settled, over a decoy copy.
        store: Where bundles are built.

    Returns:
        The decoy copy's data dictionary, then every prompt each arm
        shows under the ablated condition, at two budgets.
    """
    texts = [
        file.read_text(encoding="utf-8")
        for file in sorted((scene.file.parent / "descriptions").iterdir())
    ]
    for settled in scene.sound + scene.noisy:
        overlap = scene.overlaps.get(settled.record.name, novelty.Overlap())
        records = harness.subset(harness.ABLATED, scene.history, overlap)
        question = settled.record.question
        for arm in shelves.ARMS:
            shelf = store.shelf(scene.file, arm, records)
            for budget in (60, 2000):
                found = context.reached(arm, question, shelf, budget=budget)
                texts.append(found.prompt(question))
    return "\n".join(texts)


def test_unseen() -> None:
    """No decoy or schema text carries held-out SQL or hints.

    Decoys are named and described from the data dictionary and the
    columns' names alone, and the schema from the survey, so the
    marker held-out SQL and hints carry appears in neither, nor in
    any context shown among them. Written into the dictionary the
    decoys draw on, the marker does reach them.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        scene = harness.stage(found, "shop")
        for kind in haystack.KINDS:
            copy = haystack.inject(scene.file, folder / kind, kind, 3, seed=7)
            moved = dataclasses.replace(scene, file=copy.file)
            text = reached(moved, shelves.Shelves(folder / f"{kind}-shelves"))
            assert "CREATE TABLE" in text and bridge.CANARY not in text
            for entry in scene.sound + scene.noisy:
                assert entry.record.sql not in text
                if entry.record.evidence:
                    assert entry.record.evidence not in text
        described = scene.file.parent / "descriptions" / "orders.csv"
        with described.open("a", encoding="utf-8") as handle:
            handle.write(f"placed,The {bridge.CANARY} day.,\n")
        leaked = haystack.inject(
            scene.file, folder / "leaked", haystack.SYNONYM, 3, seed=7
        )
        assert bridge.CANARY in "\n".join(
            file.read_text(encoding="utf-8")
            for file in (leaked.file.parent / "descriptions").iterdir()
        )
