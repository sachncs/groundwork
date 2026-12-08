# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: asking a sample of prompts again and comparing replies."""

import json
from collections.abc import Mapping

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import determinism
from tests.conformance import writers


class Wavering:
    """A model that answers some prompts differently each time.

    Attributes:
        name: The model's name.
        calls: How many prompts it was asked.
    """

    name = "ollama/wavering"

    def __init__(self) -> None:
        """Creates the model with no calls."""
        self.calls = 0

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Answers steadily, unless the prompt says to waver or fail.

        Args:
            prompt: The prompt.
            schema: A JSON schema the reply must match, if any.

        Returns:
            JSON holding a word when a schema is given; the prompt
            with the call count when it says "waver"; else the
            prompt itself.

        Raises:
            groundwork.core.errors.Error: The prompt says "fail" and
                this is not the first call.
        """
        self.calls += 1
        if schema is not None:
            return json.dumps({"word": prompt})
        if "fail" in prompt and self.calls > 1:
            raise errors.Error("the model is down")
        if "waver" in prompt:
            return f"{prompt} {self.calls}"
        return prompt


def test_conformance() -> None:
    """A sample honours the Writer contract it stands in for."""
    writers.verify(determinism.Sample(Wavering(), 2, 7))


def test_repeat() -> None:
    """Identical, different and failed replies are told apart."""
    sample = determinism.Sample(Wavering(), 5, 7)
    for prompt in ("fail", "steady", "waver", "steady", "still"):
        sample.write(prompt)
    assert len(sample.kept) == 4
    model = Wavering()
    model.calls = 1
    found = sample.repeat(model)
    assert (found.asked, found.identical, found.failed) == (4, 2, 1)
    assert found.fraction() == pytest.approx(2 / 3)
    assert determinism.Determinism().fraction() is None


def test_fair() -> None:
    """The sample keeps its size and draws from the whole run."""
    sample = determinism.Sample(Wavering(), 3, 7)
    for place in range(200):
        sample.write(f"prompt {place}")
    assert len(sample.kept) == 3 and len(sample.seen) == 200
    assert max(int(prompt.split()[1]) for prompt, _, _ in sample.kept) > 2
    again = determinism.Sample(Wavering(), 3, 7)
    for place in range(200):
        again.write(f"prompt {place}")
    assert again.kept == sample.kept
    empty = determinism.Sample(Wavering(), 0, 7)
    assert empty.write("a") == "a" and not empty.kept and not empty.seen
    assert empty.repeat(Wavering()) == determinism.Determinism()
    with pytest.raises(errors.Invalid, match="-1"):
        determinism.Sample(Wavering(), -1, 7)
