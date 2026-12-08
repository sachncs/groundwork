# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every library call the product makes matches the library.

The product's adapters are tested against fakes elsewhere. Here the
boundary checks run against the real, installed libraries, and the
checker itself is shown to catch each kind of mismatch.
"""

from collections.abc import Callable

import pydantic
import pytest

from tools import boundaries


class Aliased(pydantic.BaseModel):
    """A model whose field is validated by its alias only.

    Attributes:
        word: A field whose alias is "Word".
    """

    word: str = pydantic.Field(alias="Word")


class Named(pydantic.BaseModel):
    """A model whose field is validated by its alias or its name.

    Attributes:
        word: A field whose alias is "Word".
    """

    model_config = pydantic.ConfigDict(populate_by_name=True)
    word: str = pydantic.Field(alias="Word")


def status(target: str, count: int | None, *keywords: str) -> str:
    """Checks one stand-in call.

    Args:
        target: The library object, as "module:Owner.attribute".
        count: The positional arguments passed, or None for a read.
        *keywords: The keyword arguments passed.

    Returns:
        PASS, FAIL or SKIP.
    """
    call = boundaries.Call("test", target, count, keywords)
    return boundaries.verify(call)[0]


def test_calls() -> None:
    """Every call the product makes matches the installed library."""
    pytest.importorskip("google.adk")
    pytest.importorskip("google.cloud.documentai")
    failed = [
        line
        for found, line in boundaries.verdicts()
        if found == boundaries.FAIL
    ]
    assert not failed


def test_keywords() -> None:
    """A keyword the signature does not take fails."""
    assert status("json:dumps", 1, "indent") == boundaries.PASS
    assert status("json:dumps", 1, "indentation") == boundaries.FAIL


def test_positional() -> None:
    """Too many positional arguments, or too few, fail."""
    assert status("json:dumps", 2) == boundaries.FAIL
    assert status("json:dumps", 0) == boundaries.FAIL
    assert status("json:JSONDecoder.decode", 1) == boundaries.PASS
    assert status("json:JSONDecoder.decode", 3) == boundaries.FAIL


def test_attributes() -> None:
    """A missing attribute fails; instance attributes are found."""
    assert status("json:nowhere", None) == boundaries.FAIL
    assert status("json:JSONDecodeError.msg", None) == boundaries.PASS
    assert status("json:JSONDecodeError.msg", 0) == boundaries.FAIL


def test_models() -> None:
    """A pydantic field is taken by alias, or by name when allowed."""
    assert status("tests.boundaries:Aliased", 0, "Word") == boundaries.PASS
    assert status("tests.boundaries:Aliased", 0, "word") == boundaries.FAIL
    assert status("tests.boundaries:Named", 0, "word") == boundaries.PASS
    assert status("tests.boundaries:Named", 0, "other") == boundaries.FAIL
    assert status("tests.boundaries:Named", 1) == boundaries.FAIL


def test_properties() -> None:
    """A **kwargs class takes only keywords that name a property."""
    target = "google.cloud.bigquery:QueryJobConfig"
    assert status(target, 0, "dry_run") == boundaries.PASS
    assert status(target, 0, "dry") == boundaries.FAIL


def test_messages() -> None:
    """A protocol buffer message takes only its declared fields."""
    target = "google.cloud.kms:EncryptRequest"
    assert status(target, 0, "plaintext") == boundaries.PASS
    assert status(target, 0, "context") == boundaries.FAIL
    assert status(f"{target}.plaintext", None) == boundaries.PASS


def test_absent() -> None:
    """A missing library is skipped only when it is a declared need."""
    call = boundaries.Call("test", "nowhere.module:Thing", 0, (), "nowhere")
    assert boundaries.verify(call)[0] == boundaries.SKIP
    call = boundaries.Call("test", "nowhere.module:Thing", 0, (), "json")
    assert boundaries.verify(call)[0] == boundaries.FAIL
    assert status("nowhere.module:Thing", 0) == boundaries.FAIL


def test_facts() -> None:
    """A fact whose check raises fails."""

    def broken() -> None:
        """Breaks the claim.

        Raises:
            Mismatch: Always.
        """
        raise boundaries.Mismatch("broken")

    checks: list[Callable[[], None]] = [broken, lambda: None]
    found = [
        boundaries.judge(boundaries.Fact("test", "claim", check))[0]
        for check in checks
    ]
    assert found == [boundaries.FAIL, boundaries.PASS]
