# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: replaying changes on a copy and checking watch's impact."""

import dataclasses
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import replay
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves
from groundwork.sources import sqlite
from tests.evaluation import bridge


@dataclasses.dataclass(frozen=True, slots=True)
class Scene:
    """The shop with its bridge bundle and sound gold.

    Attributes:
        file: The original database file.
        folder: A working folder.
        shelf: The bridge arm's bundle from full history, with its
            columns sketched.
        golds: The sound gold questions.
    """

    file: pathlib.Path
    folder: pathlib.Path
    shelf: shelves.Shelf
    golds: tuple[gold.Gold, ...]


@pytest.fixture(name="scene")
def fixture() -> Iterator[Scene]:
    """Builds the shop's bridge bundle and settles its gold.

    Yields:
        The scene.
    """
    with tempfile.TemporaryDirectory() as root:
        folder = pathlib.Path(root)
        found = corpus.Corpus(bridge.make(folder / "corpus"))
        file = found.file("shop")
        shelf = shelves.Shelves(folder / "shelves").shelf(
            file, "bridge", found.history("shop"), sketch=True
        )
        source = sqlite.Sqlite("shop", file)
        settled = (
            gold.settle(record, source, shelf.catalog)
            for record in scoring.held(found, "shop")
        )
        yield Scene(
            file,
            folder,
            shelf,
            tuple(entry for entry in settled if not entry.noise),
        )


def test_drop(scene: Scene) -> None:
    """A dropped column is flagged exactly where it breaks something.

    Args:
        scene: The shop and its bundle.
    """
    before = scene.file.read_bytes()
    outcome = replay.replay(
        scene.file, scene.folder / "drop", "drop", scene.golds, scene.shelf
    )
    assert outcome is not None and scene.file.read_bytes() == before
    assert outcome.target == "customers.name"
    assert outcome.changes == ("structure",)
    assert "t5" in outcome.truth and "t1" not in outcome.truth
    assert outcome.flagged == outcome.truth
    assert outcome.hits() == len(outcome.truth)
    assert outcome.total == len(scene.golds) + 5


def test_rename(scene: Scene) -> None:
    """A rename reaches the whole table: watch flags more than breaks.

    Args:
        scene: The shop and its bundle.
    """
    outcome = replay.replay(
        scene.file, scene.folder / "rename", "rename", scene.golds, scene.shelf
    )
    assert outcome is not None
    assert outcome.truth == ("t5",)
    assert set(outcome.truth) < set(outcome.flagged)
    assert "t1" in outcome.flagged


def test_remap(scene: Scene) -> None:
    """A remapped code is a redefinition the sketches reveal.

    Args:
        scene: The shop and its bundle.
    """
    outcome = replay.replay(
        scene.file, scene.folder / "remap", "remap", scene.golds, scene.shelf
    )
    assert outcome is not None
    assert outcome.target == "customers.status = 1"
    assert outcome.changes == ("redefined",)
    assert "t1" in outcome.truth
    assert "definitions/shop/active-customers" in outcome.truth
    assert set(outcome.truth) <= set(outcome.flagged)


def test_unsketched(scene: Scene) -> None:
    """Without sketches, a remap changes results watch cannot see.

    Args:
        scene: The shop and its sketched bundle.
    """
    plain = shelves.Shelves(scene.folder / "plain").shelf(
        scene.file, "bridge", ()
    )
    outcome = replay.replay(
        scene.file, scene.folder / "remap", "remap", scene.golds, plain
    )
    assert outcome is not None and outcome.truth
    assert not outcome.flagged and not outcome.changes


def test_plans(scene: Scene) -> None:
    """Keys are skipped, refused changes fall through, codes are ranked.

    Args:
        scene: The shop and its bundle.
    """
    listed = replay.plans("drop", scene.golds, ["customers.name"], "sqlite")
    assert listed[0].column != "name"
    coded = replay.plans("remap", scene.golds, [], "sqlite")
    assert [plan.code for plan in coded] == ["1", "'O'"]
    with pytest.raises(errors.Invalid):
        replay.plans("swap", scene.golds, [], "sqlite")
    refused = replay.Plan("drop", "customers", "id")
    assert replay.alter(scene.file, scene.folder / "x", [refused]) is None
    text = replay.Plan("remap", "orders", "state", "'O'")
    made = replay.alter(scene.file, scene.folder / "y", [refused, text])
    assert made is not None and made[0] is text
    source = sqlite.Sqlite("shop", made[1])
    rows = source.query(
        "SELECT state FROM orders WHERE id = 2", None, gold.LIMITS
    ).rows
    assert rows == (("O*",),)
    assert not replay.replay(
        scene.file, scene.folder / "z", "remap", (), scene.shelf
    )
