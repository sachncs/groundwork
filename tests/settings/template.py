# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: the starter configuration is valid and one-word keyed."""

import pathlib
import re
import tempfile

import pytest
import yaml

from groundwork.core import errors
from groundwork.settings import config
from groundwork.settings import template

WORD = re.compile(r"^[a-z]+$")


def words(node: object) -> list[str]:
    """Lists every mapping key in a YAML document.

    Args:
        node: A parsed YAML node.

    Returns:
        The keys, depth first.
    """
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            found.append(str(key))
            found.extend(words(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(words(value))
    return found


def test_roundtrip() -> None:
    """The written template loads as a valid, deployable config."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "groundwork.yaml"
        template.write(path)
        loaded = config.load(path)
    assert loaded.access.mode == "user"
    assert config.deployable(loaded).region == "us-central1"


def test_keys() -> None:
    """Every key in the template is one lowercase word."""
    keys = words(yaml.safe_load(template.TEMPLATE))
    assert keys
    assert all(WORD.match(key) for key in keys), keys


def test_comments() -> None:
    """The template explains itself with comments."""
    assert template.TEMPLATE.count("#") >= 10


def test_overwrite() -> None:
    """An existing file is never overwritten."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "groundwork.yaml"
        path.write_text("keep", encoding="utf-8")
        with pytest.raises(errors.Invalid, match="exists"):
            template.write(path)
        assert path.read_text(encoding="utf-8") == "keep"
        with pytest.raises(errors.Invalid):
            template.write(pathlib.Path(folder) / "missing" / "x.yaml")
