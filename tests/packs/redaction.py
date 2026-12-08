# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a pack's patterns redact text before it reaches a model."""

import json
import pathlib
from collections.abc import Mapping

from groundwork.packs import pack
from groundwork.packs import redaction
from tests.conformance import writers

PACKS = pathlib.Path(__file__).resolve().parents[2] / "packs"
PAN = "ABCDE1234F"


class Recorder:
    """A writer that keeps each prompt and answers with JSON.

    Attributes:
        name: The model identifier.
        prompts: Every prompt received, in order.
    """

    def __init__(self) -> None:
        """Creates the writer."""
        self.name = "gemini-x"
        self.prompts: list[str] = []

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Keeps the prompt and answers with one word.

        Args:
            prompt: The prompt.
            schema: The schema; when given, the reply is JSON.

        Returns:
            The reply.
        """
        self.prompts.append(prompt)
        return json.dumps({"word": "one"}) if schema else "one"


def test_redact() -> None:
    """Every match of every pattern is replaced with its name."""
    finance = pack.Pack.load(PACKS / "finance")
    retail = pack.Pack.load(PACKS / "retail")
    redactor = redaction.Redactor.gather([finance, retail])
    text = f"PAN {PAN}, Aadhaar 2345 6789 0123, card 4111111111111111."
    assert redactor.redact(text) == (
        "PAN [redacted:pan], Aadhaar [redacted:aadhaar],"
        " card [redacted:account]."
    )
    assert redactor.redact("Revenue was 1,200.50.") == "Revenue was 1,200.50."
    assert redaction.Redactor().redact(PAN) == PAN


def test_writer() -> None:
    """The writer passes the seam's contract and redacts each prompt."""
    recorder = Recorder()
    patterns = [pack.Pattern("pan", "[A-Z]{5}[0-9]{4}[A-Z]")]
    wrapped = redaction.Writer(recorder, redaction.Redactor(patterns))
    writers.verify(wrapped)
    assert wrapped.name == "gemini-x"
    assert wrapped.write(f"Holder {PAN} and {PAN}.") == "one"
    assert recorder.prompts[-1] == "Holder [redacted:pan] and [redacted:pan]."
    assert not any(PAN in prompt for prompt in recorder.prompts)
