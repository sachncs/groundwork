# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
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
    deploy = config.deployable(loaded)
    assert deploy.region == "us-central1"
    assert deploy.scheduler and deploy.scheduler.endswith(".com")
    assert (deploy.number, deploy.instances, deploy.groups) == ("", 10, ())
    assert (deploy.service, deploy.job) == ("groundwork", "groundwork-job")
    assert deploy.gate.refusal == config.Refusal(accuracy=0.9, wrong=0.05)
    server = loaded.server
    assert server.url == "https://mcp.example.com"
    assert server.secret == "GROUNDWORK_SECRET"
    assert server.google == config.Google(
        client="GROUNDWORK_CLIENT", secret="GROUNDWORK_PASSWORD"
    )
    assert server.vault.key and server.vault.key.startswith("projects/")
    assert server.codes == "codes" and server.redirects == ()
    assert not server.development.enabled
    assert loaded.evaluation.endpoints == {}
    assert not loaded.evaluation.mutations
    assert deploy.worker != deploy.account
    assert deploy.gate.sensitivity == 0.8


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
