# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every configuration and plan key is read somewhere.

A key that loads but that no code reads is configurable but ignored.
These tests walk the settings model and the plan's values, and search
the source for each field as an attribute, outside the module that
declares it. The search is plain text, so it proves a key is
referenced, not how it is used.
"""

import dataclasses
import pathlib
import re
import typing
from collections.abc import Iterator

import pydantic

from groundwork.evaluation import plan as plans
from groundwork.settings import config

ROOT = pathlib.Path(__file__).resolve().parents[2] / "groundwork"
DECLARED = (ROOT / "settings" / "config.py", ROOT / "evaluation" / "plan.py")


def models(kind: object) -> Iterator[type[pydantic.BaseModel]]:
    """Finds the models an annotation holds, however nested.

    Args:
        kind: A field's annotation.

    Yields:
        Each model class inside it, such as Source in a tuple.
    """
    if isinstance(kind, type) and issubclass(kind, pydantic.BaseModel):
        yield kind
        return
    for inner in typing.get_args(kind):
        yield from models(inner)


def fields(
    model: type[pydantic.BaseModel], trail: str = ""
) -> Iterator[tuple[str, str]]:
    """Lists every field of a model and the models inside it.

    Args:
        model: The model.
        trail: The dotted path to the model.

    Yields:
        Each field's dotted path and name.
    """
    for name, field in model.model_fields.items():
        path = f"{trail}.{name}" if trail else name
        yield path, name
        for inner in models(field.annotation):
            yield from fields(inner, path)


def members(kind: type, trail: str) -> Iterator[tuple[str, str]]:
    """Lists every field of a plan value and the values inside it.

    Args:
        kind: A frozen dataclass of the plan.
        trail: The dotted path to it.

    Yields:
        Each field's dotted path and name.
    """
    hints = typing.get_type_hints(kind)
    for field in dataclasses.fields(kind):
        path = f"{trail}.{field.name}"
        yield path, field.name
        for inner in (hints[field.name], *typing.get_args(hints[field.name])):
            if dataclasses.is_dataclass(inner) and isinstance(inner, type):
                yield from members(inner, path)


def source() -> str:
    """Reads the code that may read a key.

    Returns:
        Every module of the product, but the two that declare keys.
    """
    return "\n".join(
        file.read_text(encoding="utf-8")
        for file in sorted(ROOT.rglob("*.py"))
        if file not in DECLARED
    )


def unread(found: Iterator[tuple[str, str]]) -> list[str]:
    """Names the fields no code reads as an attribute.

    Args:
        found: Each field's dotted path and name.

    Returns:
        The dotted paths of the fields never referenced.
    """
    text = source()
    return [
        path for path, name in found if not re.search(rf"\.{name}\b", text)
    ]


def test_settings() -> None:
    """Every groundwork.yaml key is referenced by the code."""
    found = list(fields(config.Config))
    assert len(found) > 80
    assert ("documents.xbrl", "xbrl") in found
    assert unread(iter(found)) == []


def test_plan() -> None:
    """Every key of the evaluation plan is referenced by the code."""
    found = list(members(plans.Plan, "plan"))
    assert ("plan.pools.path", "path") in found
    assert ("plan.runner.parallel", "parallel") in found
    assert unread(iter(found)) == []


def test_catches() -> None:
    """A key nothing reads is reported."""

    class Stray(pydantic.BaseModel):
        """A model with one key no code reads.

        Attributes:
            zebrafish: Read by nothing.
        """

        zebrafish: int = 0

    assert unread(fields(Stray)) == ["zebrafish"]
