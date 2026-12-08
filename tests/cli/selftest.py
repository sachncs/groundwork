# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the mutation self-test serves its own copy of the bundle."""

import importlib
import pathlib
import tempfile
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from groundwork.bundle import bundle
from groundwork.cli import evidence
from groundwork.cli import main
from groundwork.cli import selftest
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.arms import agent
from groundwork.settings import config
from tests.build import fakes as building
from tests.cli import fakes
from tests.conformance import arms

STAMP = "20261201T000000Z"
CONCEPTS = (
    values.Concept("glossary/alpha", "Reference", "Alpha", "Alpha."),
    values.Concept("glossary/beta", "Reference", "Beta", "Beta."),
)
QUESTIONS = """\
questions:
  - {name: alpha, text: "What is alpha?", family: needle, judge: refusal,
     gold: {kind: outcome, value: null}}
"""
PLAN = """\
arms: [full]
runs: 1
pools: {gold: {path: questions/real.yaml}}
mutations: [description]
"""


@pytest.fixture(name="folder")
def fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[pathlib.Path]:
    """Runs each test in a folder holding a two-concept bundle.

    Args:
        monkeypatch: Changes the working directory.

    Yields:
        The folder.
    """
    with tempfile.TemporaryDirectory() as name:
        monkeypatch.chdir(name)
        root = pathlib.Path(name)
        bundle.Bundle(root / "bundle").publish(CONCEPTS)
        yield root


def running() -> list[threading.Thread]:
    """Lists the self-test's server threads still alive.

    Returns:
        The threads.
    """
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == selftest.NAME and thread.is_alive()
    ]


def test_caught(
    folder: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A description swap is caught through a local server.

    The agent relies on alpha's description, read over MCP. The
    deployed endpoint is called only by the evaluation's own trial;
    every call of the self-test goes to 127.0.0.1, its servers stop,
    and the configured bundle is never written.

    Args:
        folder: The test's folder.
        capsys: Captures the output.
    """
    fakes.settings(folder, evaluation={"mutations": True})
    (folder / "questions").mkdir()
    (folder / "questions" / "real.yaml").write_text(QUESTIONS, "utf-8")
    (folder / "plan.yaml").write_text(PLAN, "utf-8")
    before = (folder / "bundle" / "glossary" / "alpha.md").read_bytes()
    speaker = fakes.Speaker("glossary/alpha", "Alpha.")
    parts = wiring.Overrides(
        subject=agent.Agent(speaker.converse),
        sources={},
        commit=fakes.COMMIT,
        clock=building.clock,
        environ=fakes.ENVIRON,
    )
    argv = ["evaluate", "--plan", "plan.yaml", "--config", "groundwork.yaml"]
    assert main.main(argv, parts) == 0
    assert "caught 1 of 1 mutations" in capsys.readouterr().out
    kept = evidence.read(folder / "runs" / STAMP)
    assert kept.sensitivity is not None
    assert (kept.sensitivity.caught, kept.sensitivity.total) == (1, 1)
    assert (
        "caught: 1 of 1 right fell to 0"
        in kept.sensitivity.detail["description"]
    )
    deployed = "http://localhost:8080/mcp"
    assert speaker.endpoints[0] == deployed
    assert speaker.endpoints.count(deployed) == 1
    local = speaker.endpoints[1:]
    assert len(local) == 2
    assert all(found.startswith(fakes.LOCAL) for found in local)
    assert not running()
    after = (folder / "bundle" / "glossary" / "alpha.md").read_bytes()
    assert after == before


def stage(folder: pathlib.Path) -> selftest.Stage:
    """Prepares a stage over the folder's bundle.

    Args:
        folder: The test's folder.

    Returns:
        The stage, not yet entered.
    """
    path = str(folder / "bundle")
    settings = config.Config.model_validate(
        {"version": "0.5", "bundle": {"path": path}}
    )
    return selftest.Stage(settings, {}, None, building.clock)


def test_stage(folder: pathlib.Path) -> None:
    """Publishing changes what the local servers answer, not the bundle.

    Each principal gets a server of its own; leaving the stage stops
    them all and removes the copy.

    Args:
        folder: The test's folder.
    """
    speaker = fakes.Speaker("glossary/alpha", "Beta.")
    ana = values.Principal("ana@acme.com")
    bob = values.Principal("bob@acme.com")
    question = values.Question(
        name="q",
        text="?",
        family="needle",
        judge="refusal",
        gold=values.Gold(kind="outcome", value=None),
    )
    with stage(folder) as staged:
        copy = staged.root
        product = selftest.Product(agent.Agent(speaker.converse), staged)
        assert product.answer(question, ana).refused
        swapped = values.Concept("glossary/alpha", "Reference", "A", "Beta.")
        staged.publish([swapped])
        assert not product.answer(question, ana).refused
        arms.verify(product, question, bob)
        assert staged.endpoint(ana) != staged.endpoint(bob)
        assert len(running()) == 2
        names = {concept.path for concept in bundle.Bundle(copy).load()}
        assert names == {"glossary/alpha"}
    assert not running()
    assert not copy.exists()
    kept = bundle.Bundle(folder / "bundle").read("glossary/alpha")
    assert kept.description == "Alpha."


def test_unentered(folder: pathlib.Path) -> None:
    """A stage never entered serves nothing and removes nothing.

    Args:
        folder: The test's folder.
    """
    idle = stage(folder)
    with pytest.raises(errors.Error, match="not entered"):
        idle.current()
    idle.__exit__(None, None, None)
    assert (folder / "bundle" / "glossary" / "alpha.md").is_file()
    missing = stage(folder / "missing")
    with pytest.raises(errors.Invalid, match="cannot copy"):
        with missing:
            pass
    assert missing.folder is None


def test_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without uvicorn the self-test refuses with a clear message.

    Args:
        monkeypatch: Hides the module.
    """

    def hide(name: str) -> Any:
        """Fails to import uvicorn.

        Args:
            name: The module's name.

        Raises:
            ImportError: Always.
        """
        raise ImportError(name)

    monkeypatch.setattr(importlib, "import_module", hide)
    with pytest.raises(errors.Invalid, match="uvicorn"):
        selftest.uvicorn()


def test_failed() -> None:
    """A server that cannot start is stopped and reported."""

    def broken(url: str) -> Any:
        """Builds an application that fails its startup.

        Args:
            url: The base URL; unused.

        Returns:
            An ASGI application whose lifespan fails.
        """
        del url

        async def app(scope: Any, receive: Any, send: Any) -> None:
            """Fails every lifespan startup.

            Args:
                scope: The ASGI scope.
                receive: Reads messages.
                send: Writes messages.

            Raises:
                RuntimeError: Always.
            """
            del scope, receive, send
            raise RuntimeError("no start")

        return app

    listener = selftest.Listener(broken)
    with pytest.raises(errors.Error, match="no self-test server"):
        listener.start()
    assert not listener.thread.is_alive()
