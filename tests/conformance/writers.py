# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Writer must honour."""

import json

from groundwork.core import seams


def verify(subject: seams.Writer) -> None:
    """Asserts that a writer returns text, and JSON when asked.

    Args:
        subject: The writer under test.
    """
    assert isinstance(subject, seams.Writer)
    assert isinstance(subject.write("Say one word."), str)
    schema = {
        "type": "object",
        "properties": {"word": {"type": "string"}},
        "required": ["word"],
    }
    parsed = json.loads(subject.write("Give a word.", schema))
    assert isinstance(parsed, dict) and "word" in parsed
