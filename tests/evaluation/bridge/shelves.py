# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: building each arm's bundle once, from history alone."""

import dataclasses
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.bundle import sketches
from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import scoring
from groundwork.evaluation.bridge import shelves
from groundwork.retrieval import lookup
from tests.evaluation import bridge


@pytest.fixture(name="folder")
def fixture() -> Iterator[pathlib.Path]:
    """Writes the tiny shop corpus in a fresh folder.

    Yields:
        A folder holding the corpus, under "corpus", with room for
        bundles beside it.
    """
    with tempfile.TemporaryDirectory() as root:
        bridge.make(pathlib.Path(root) / "corpus")
        yield pathlib.Path(root)


def written(root: pathlib.Path) -> str:
    """Reads every file under a folder.

    Args:
        root: The folder.

    Returns:
        The text of every file, joined.
    """
    return "\n".join(
        file.read_text(encoding="utf-8")
        for file in sorted(root.rglob("*"))
        if file.is_file()
    )


def origin(concept: values.Concept) -> object:
    """Reads where a discovered definition was found.

    Args:
        concept: The definition.

    Returns:
        Its discovery record's origin.
    """
    found = concept.extensions["x-groundwork-discovery"]
    assert isinstance(found, dict)
    return found["origin"]


def test_arms(folder: pathlib.Path) -> None:
    """The table arm has tables only; the bridge arm adds definitions.

    Args:
        folder: The corpus's parent folder.
    """
    found = corpus.Corpus(folder / "corpus")
    store = shelves.Shelves(folder / "shelves")
    file = found.file("shop")
    table = store.shelf(file, "table", found.history("shop"))
    assert sorted(table.concepts) == ["bigquery/customers", "bigquery/orders"]
    assert table.catalog["orders"][-1] == "placed"
    assert not table.failures
    span = store.shelf(file, "bridge", found.history("shop"))
    assert "definitions/shop/active-customers" in span.concepts
    assert "definitions/shop/open-orders" in span.concepts
    cold = store.shelf(file, "bridge")
    assert "definitions/shop/open-orders" in cold.concepts
    path = "definitions/shop/active-customers"
    assert origin(span.concepts[path]) == "dictionary"
    assert origin(cold.concepts[path]) == "dictionary"
    assert "# Past uses" in span.concepts["bigquery/customers"].body
    assert "# Past uses" not in cold.concepts["bigquery/customers"].body
    text = written(span.root)
    assert "groundwork/none" in text


def test_cached(folder: pathlib.Path) -> None:
    """Identical inputs build once; harness shares the bridge's bundle.

    Args:
        folder: The corpus's parent folder.
    """
    found = corpus.Corpus(folder / "corpus")
    store = shelves.Shelves(folder / "shelves")
    file = found.file("shop")
    past = found.history("shop")
    assert store.shelf(file, "table", past) is store.shelf(file, "table")
    first = store.shelf(file, "bridge", past)
    assert store.shelf(file, "bridge", list(past)) is first
    assert store.shelf(file, "bridge", past[:2]) is not first
    assert first.harness is None and not store.lookups
    looped = store.shelf(file, "harness", past)
    assert looped.root == first.root and looped.concepts is first.concepts
    assert looped.harness is not None and len(store.lookups) == 1
    assert store.shelf(file, "bridge", past) is looped
    assert store.shelf(file, "harness", past) is looped
    assert store.shelf(file, "harness", past[:2]).harness is not None
    assert len(store.built) == 3 and len(store.lookups) == 1
    assert not store.skipped()
    store.lookups[file] = lookup.Lookup(skipped={"t.c": "Timeout: slow"})
    assert store.skipped() == ("shop t.c: Timeout: slow",)
    again = shelves.Shelves(folder / "shelves")
    rebuilt = again.shelf(file, "bridge", past)
    assert written(rebuilt.root) == written(first.root)
    with pytest.raises(errors.Invalid):
        store.shelf(file, "both")


def test_dropped(folder: pathlib.Path) -> None:
    """A bundle let go leaves disk and memory, and is built again.

    Args:
        folder: The corpus's parent folder.
    """
    found = corpus.Corpus(folder / "corpus")
    store = shelves.Shelves(folder / "shelves")
    file = found.file("shop")
    past = found.history("shop")
    span = store.shelf(file, "harness", past)
    table = store.shelf(file, "table")
    store.drop(file, past)
    assert not span.root.exists() and table.root.exists()
    assert len(store.built) == 1
    store.drop(file, past)
    again = store.shelf(file, "bridge", past)
    assert again.root == span.root and again.root.exists()
    assert sorted(again.concepts) == sorted(span.concepts)
    store.failures.add("a build failed")
    store.drop(file, past)
    assert store.reported() == ("a build failed",)


def test_shared(folder: pathlib.Path) -> None:
    """Builds of one file share a memo and build what afresh builds.

    Args:
        folder: The corpus's parent folder.
    """
    found = corpus.Corpus(folder / "corpus")
    file = found.file("shop")
    past = found.history("shop")
    store = shelves.Shelves(folder / "shelves")
    store.shelf(file, "bridge", past[:1])
    memo = store.memos[file]
    assert memo.proposals and memo.traced
    shared = store.shelf(file, "bridge", past)
    assert list(store.memos) == [file] and store.memos[file] is memo
    fresh = shelves.Shelves(folder / "fresh").shelf(file, "bridge", past)
    assert shared.concepts == fresh.concepts
    assert written(shared.root) == written(fresh.root)


def test_sketched(folder: pathlib.Path) -> None:
    """A build asked to sketch is its own, and sketches every table.

    Args:
        folder: The corpus's parent folder.
    """
    found = corpus.Corpus(folder / "corpus")
    store = shelves.Shelves(folder / "shelves")
    file = found.file("shop")
    plain = store.shelf(file, "table")
    sketched = store.shelf(file, "table", sketch=True)
    assert sketched is not plain
    tables = [
        concept
        for concept in sketched.concepts.values()
        if concept.binding is not None
    ]
    assert tables and all(sketches.recorded(table) for table in tables)
    assert not any(
        sketches.recorded(concept) for concept in plain.concepts.values()
    )


def test_sealed(folder: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The build path never reads held-out SQL or evidence.

    The scorer's reader is made to fail, every build the evaluation
    can ask for is run, and no held-out word may reach a bundle. A
    held-out question handed in as history is refused outright, and
    the canary is shown to be caught when history does carry it.

    Args:
        folder: The corpus's parent folder.
        monkeypatch: Replaces the scorer's reader.
    """

    def refuse(*arguments: object) -> None:
        """Fails whenever held-out questions are revealed.

        Args:
            *arguments: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError(f"the build path revealed {arguments}")

    monkeypatch.setattr(scoring, "held", refuse)
    found = corpus.Corpus(folder / "corpus")
    store = shelves.Shelves(folder / "shelves")
    file = found.file("shop")
    past = found.history("shop")
    for arm in shelves.ARMS:
        for records in ((), past, past[1:]):
            store.shelf(file, arm, records)
    assert bridge.CANARY not in written(folder / "shelves")
    asked = found.asked("shop")
    with pytest.raises(errors.Invalid):
        store.shelf(file, "bridge", asked)
    monkeypatch.undo()
    (leaked,) = [
        dataclasses.replace(record, split=corpus.HISTORY)
        for record in scoring.held(found, "shop")
        if record.name == "t5"
    ]
    exposed = store.shelf(file, "bridge", (*past, leaked))
    assert bridge.CANARY in written(exposed.root)


def test_blank() -> None:
    """The blank writer ignores what it is asked."""
    writer = shelves.Blank()
    assert writer.write("a", {"type": "object"}) == shelves.EMPTY
    assert shelves.moment() == shelves.MOMENT
