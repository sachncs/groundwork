# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the schema judge."""

import json

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.judges import schema
from tests.conformance import judges
from tests.evaluation.judges import trial

SHAPE = {
    "type": "object",
    "required": ["entity", "pat"],
    "properties": {
        "entity": {"type": "string"},
        "pat": {"type": ["number", "null"]},
        "periods": {"type": "array"},
        "detail": {
            "type": "object",
            "required": ["page"],
            "properties": {"page": {"type": "integer"}},
        },
    },
}


def written(value: object) -> values.Answer:
    """Builds an answer whose text is a value as JSON.

    Args:
        value: The value to write.

    Returns:
        The answer.
    """
    return values.Answer(text=json.dumps(value))


def test_conformance() -> None:
    """JSON matching the schema passes; a wrong type fails."""
    judges.verify(
        schema.Schema(),
        trial("schema", SHAPE),
        written({"entity": "X", "pat": None, "periods": [], "flag": True}),
        written({"entity": "X", "pat": True}),
    )


def test_violations() -> None:
    """Every violation is reported, nested ones by their path."""
    verdict = schema.Schema().rule(
        trial("schema", SHAPE),
        written({"pat": 1.5, "detail": {"page": 2.5}}),
    )
    assert verdict.reason == (
        "$.entity is missing; $.detail.page is not integer"
    )


def test_text() -> None:
    """Text that is not JSON fails with the parser's message."""
    verdict = schema.Schema().rule(
        trial("schema", SHAPE), values.Answer(text="PAT is 5")
    )
    assert verdict.reason == "the answer is not JSON: Expecting value"


def test_scalar() -> None:
    """A scalar is checked against its type alone."""
    shape = {"type": "string", "required": ["x"]}
    assert schema.Schema().rule(trial("schema", shape), written("ok")).passed


def test_invalid() -> None:
    """Malformed schemas are broken questions."""
    subject = schema.Schema()
    with pytest.raises(errors.Invalid):
        subject.rule(trial("schema", {"type": "decimal"}), written(1))
    with pytest.raises(errors.Invalid):
        subject.rule(trial("schema", ["object"]), written(1))
