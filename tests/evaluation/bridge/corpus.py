# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: reading a corpus, with held-out questions kept unrevealed."""

import json
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import corpus
from tests.evaluation import bridge


@pytest.fixture(name="folder")
def fixture() -> Iterator[pathlib.Path]:
    """Writes the tiny shop corpus in a fresh folder.

    Yields:
        The corpus folder.
    """
    with tempfile.TemporaryDirectory() as root:
        yield bridge.make(pathlib.Path(root))


def test_history(folder: pathlib.Path) -> None:
    """History comes with its SQL and evidence, in file order.

    Args:
        folder: The corpus folder.
    """
    past = corpus.Corpus(folder).history("shop")
    assert [entry.name for entry in past] == ["h1", "h2", "h3", "h4"]
    assert past[0].sql.startswith("SELECT COUNT(*)")
    assert past[0].evidence == "active customers refers to status = 1"
    assert past[0].difficulty == "unknown"


def test_asked(folder: pathlib.Path) -> None:
    """Held-out questions keep only their words.

    Args:
        folder: The corpus folder.
    """
    asked = corpus.Corpus(folder).asked("shop")
    assert [entry.name for entry in asked] == ["t1", "t2", "t3", "t4", "t5"]
    assert all(not entry.sql and not entry.evidence for entry in asked)
    assert not any(bridge.CANARY in repr(entry) for entry in asked)


def test_databases(folder: pathlib.Path) -> None:
    """Only folders holding their own file are databases.

    Args:
        folder: The corpus folder.
    """
    (folder / "databases" / "empty").mkdir()
    found = corpus.Corpus(folder)
    assert found.databases() == ("shop",)
    assert found.file("shop").name == "shop.sqlite"
    with pytest.raises(errors.Invalid):
        found.file("empty")
    assert not found.history("empty")


def test_bridges(folder: pathlib.Path) -> None:
    """Mappings are read per database, and are optional.

    Args:
        folder: The corpus folder.
    """
    (link,) = corpus.Corpus(folder).bridges("shop")
    assert link.concept == "active customers"
    assert link.columns == ("customers.status",)
    (folder / "mappings.jsonl").unlink()
    assert not corpus.Corpus(folder).bridges("shop")


def test_malformed(folder: pathlib.Path) -> None:
    """A corpus that breaks the format is refused, never half read.

    Args:
        folder: The corpus folder.
    """
    with pytest.raises(errors.Invalid):
        corpus.Corpus(folder / "databases")
    questions = folder / "questions.jsonl"
    for line in (
        "{not json",
        "[1, 2]",
        json.dumps({"id": 1, "database": "shop", "split": "dev"}),
        json.dumps({"id": 1, "database": "shop", "split": "test"}),
    ):
        questions.write_text(line + "\n", encoding="utf-8")
        with pytest.raises(errors.Invalid):
            corpus.Corpus(folder).asked("shop")
    (folder / "mappings.jsonl").write_text(
        json.dumps({"concept": "x", "columns": "a.b"}), encoding="utf-8"
    )
    with pytest.raises(errors.Invalid):
        corpus.Corpus(folder).bridges("shop")
    questions.write_bytes(b"\xff")
    with pytest.raises(errors.Invalid):
        corpus.Corpus(folder).history("shop")


def test_field() -> None:
    """Fields are read as text; structures and nulls are empty."""
    entry = {"id": 3, "list": [1], "none": None}
    assert corpus.field(entry, "id") == "3"
    assert corpus.field(entry, "list") == ""
    assert corpus.field(entry, "none") == ""
    assert corpus.field(entry, "missing") == ""
