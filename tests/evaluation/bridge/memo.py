# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: keeping every model reply on disk, one folder per model."""

import json
import pathlib
import tempfile
from collections.abc import Iterator, Mapping

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import memo
from tests.conformance import writers


class Counting:
    """A writer that counts its calls and can be told to fail.

    Attributes:
        name: The model's name.
        calls: The prompts it was asked, in order.
        broken: True to fail every call.
    """

    def __init__(self, name: str = "ollama_chat/local-x") -> None:
        """Creates the writer.

        Args:
            name: The model's name.
        """
        self.name = name
        self.calls: list[str] = []
        self.broken = False

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Answers with the prompt, or JSON when a schema is given.

        Args:
            prompt: The prompt.
            schema: A JSON schema, if any.

        Returns:
            The reply.

        Raises:
            groundwork.core.errors.Error: The writer is broken.
        """
        if self.broken:
            raise errors.Error("the model is down")
        self.calls.append(prompt)
        if schema is not None:
            return json.dumps({"word": prompt})
        return f"{self.name}: {prompt}"


@pytest.fixture(name="folder")
def fixture() -> Iterator[pathlib.Path]:
    """Gives a fresh scratch folder.

    Yields:
        The folder, removed afterwards.
    """
    with tempfile.TemporaryDirectory() as root:
        yield pathlib.Path(root)


def test_conformance(folder: pathlib.Path) -> None:
    """A memo is a writer like any other.

    Args:
        folder: A scratch folder.
    """
    writers.verify(memo.Memo(Counting(), folder, {}))


def test_resume(folder: pathlib.Path) -> None:
    """A second run reads every reply the first kept.

    Args:
        folder: A scratch folder.
    """
    model = Counting()
    first = memo.Memo(model, folder, {"temperature": 0.0})
    assert first.write("one") == "ollama_chat/local-x: one"
    assert first.write("one") == "ollama_chat/local-x: one"
    assert (first.hits, first.misses) == (1, 1)
    second = memo.Memo(model, folder, {"temperature": 0.0})
    assert second.write("one") == "ollama_chat/local-x: one"
    assert second.write("two") == "ollama_chat/local-x: two"
    assert model.calls == ["one", "two"]
    assert not list(folder.rglob("*.part"))
    shaped = second.write("one", {"required": ["word"]})
    assert json.loads(shaped) == {"word": "one"}


def test_models(folder: pathlib.Path) -> None:
    """Replies are never shared between models or options.

    Args:
        folder: A scratch folder.
    """
    one, two = Counting("ollama/a"), Counting("ollama/b")
    first = memo.Memo(one, folder, {})
    second = memo.Memo(two, folder, {})
    assert first.root != second.root
    assert first.write("hi") == "ollama/a: hi"
    assert second.write("hi") == "ollama/b: hi"
    assert first.key("hi") != second.key("hi")
    colder = memo.Memo(one, folder, {"temperature": 1.0})
    assert colder.key("hi") != first.key("hi")
    assert memo.folder(folder, "a/b") != memo.folder(folder, "a-b")
    name = first.key("hi")
    file = first.root / name[: memo.SPREAD] / f"{name}.json"
    file.write_text(
        json.dumps({"model": "ollama/b", "reply": "stolen"}), encoding="utf-8"
    )
    assert first.write("hi") == "ollama/a: hi"
    file.write_text("not json", encoding="utf-8")
    assert first.write("hi") == "ollama/a: hi"
    assert one.calls == ["hi", "hi", "hi"]


def test_failure(folder: pathlib.Path) -> None:
    """A failed call keeps nothing, so it is asked again.

    Args:
        folder: A scratch folder.
    """
    model = Counting()
    cached = memo.Memo(model, folder, {})
    model.broken = True
    with pytest.raises(errors.Error):
        cached.write("hi")
    assert not list(folder.rglob("*.json"))
    model.broken = False
    assert cached.write("hi") == "ollama_chat/local-x: hi"
