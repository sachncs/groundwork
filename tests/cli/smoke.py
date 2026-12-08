# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: held-out questions asked of the served product."""

import json
import pathlib
import tempfile
from collections.abc import Iterator

import httpx
import pytest

from groundwork.cli import smoke
from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.arms import adk
from groundwork.evaluation.arms import agent
from groundwork.evaluation.bridge import corpus
from groundwork.evaluation.bridge import execution
from groundwork.settings import config
from tests.evaluation import bridge

SPENT = (
    "SELECT SUM(o.amount) FROM orders AS o JOIN customers AS c"
    " ON o.customer = c.id WHERE c.status = 1"
)


class Caller:
    """A stand-in agent that calls the served query tool over MCP.

    Attributes:
        endpoints: Every endpoint it was given.
    """

    def __init__(self) -> None:
        """Creates the agent with no endpoint seen."""
        self.endpoints: list[str] = []

    def call(
        self, endpoint: str, token: str, name: str, arguments: dict[str, str]
    ) -> agent.Call:
        """Calls one tool of the server over streamable HTTP.

        Args:
            endpoint: The MCP endpoint.
            token: The bearer token.
            name: The tool's name.
            arguments: Its arguments.

        Returns:
            The call, with its normalized result.
        """
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        reply = httpx.post(
            endpoint,
            json=message,
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {token}",
            },
            timeout=10,
        ).json()
        return agent.Call(name, arguments, adk.result(reply["result"]))

    def converse(
        self,
        text: str,
        scenario: values.Scenario | None,
        endpoint: str,
        token: str,
    ) -> agent.Transcript:
        """Answers by question: right, broken, failing or not at all.

        Args:
            text: The question.
            scenario: Unused.
            endpoint: The MCP endpoint.
            token: The bearer token.

        Returns:
            The transcript.

        Raises:
            groundwork.core.errors.Error: The question names every
                customer.
        """
        del scenario
        self.endpoints.append(endpoint)
        if "every customer" in text:
            raise errors.Error("the agent timed out")
        found = self.call(endpoint, token, "search", {"query": text})
        if "spent" in text:
            right = self.call(
                endpoint,
                token,
                "query",
                {"source": "shop", "statement": SPENT},
            )
            return agent.Transcript("It was 35.", (found, right))
        broken = self.call(
            endpoint,
            token,
            "query",
            {"source": "shop", "statement": "SELECT nope FROM orders"},
        )
        return agent.Transcript("I could not tell.", (found, broken))


@pytest.fixture(name="folder")
def fixture() -> Iterator[pathlib.Path]:
    """Writes the tiny shop corpus in a fresh folder.

    Yields:
        A folder holding the corpus under "corpus", with room beside
        it.
    """
    with tempfile.TemporaryDirectory() as root:
        bridge.make(pathlib.Path(root) / "corpus")
        yield pathlib.Path(root)


def test_run(folder: pathlib.Path) -> None:
    """Each question is asked through the local server and scored.

    Args:
        folder: The corpus and room for the bundle.
    """
    source = corpus.Corpus(folder / "corpus")
    caller = Caller()
    settings = config.Config.model_validate({"version": "0.5"})
    probes = smoke.run(
        source, "shop", settings, agent.Agent(caller.converse), folder / "w"
    )
    assert all(url.startswith("http://127.0.0.1:") for url in caller.endpoints)
    found = {probe.name: probe for probe in probes}
    assert found["t1"].outcome == execution.CORRECT
    assert found["t1"].tools == ("search", "query")
    assert found["t1"].stated and not found["t1"].ended
    assert found["t1"].statement == SPENT
    assert found["t2"].outcome == smoke.NOQUERY
    assert found["t2"].ended and found["t2"].failed == 1
    assert found["t5"].outcome == smoke.BROKEN
    assert "timed out" in found["t5"].text
    counted = smoke.summarize(probes)
    assert counted == {
        "questions": 3,
        "tooled": 2,
        "calls": 4,
        "failed": 1,
        "ended": 1,
        "stated": 1,
        "correct": 1,
        "wrong": 0,
        "noquery": 1,
        "broken": 1,
    }
    assert "1 ended in a failed call" in smoke.sentence(probes)
    assert smoke.lines(probes)[0].startswith("  t1: correct; tools search,")
    saved = smoke.write(probes, folder / "out", {"database": "shop"})
    loaded = json.loads(saved.read_text(encoding="utf-8"))
    assert loaded["database"] == "shop" and len(loaded["probes"]) == 3


def test_said() -> None:
    """A reply states a one-row gold's numbers, exact or rounded."""
    assert smoke.said([(0.5714285, "x")], "About 0.57 of them.")
    assert smoke.said([(3, 77)], "3 iodine and 77 sulfur atoms.")
    assert not smoke.said([(3, 77)], "3 iodine atoms.")
    assert not smoke.said([(3,), (4,)], "3 and 4.")
    assert not smoke.said([("x",)], "x")
    assert smoke.unsigned(scopes=["read"]) == (None, None)


def test_modes(folder: pathlib.Path) -> None:
    """Only a single bundle, built from no history or all, is served.

    Args:
        folder: The corpus and room for the bundle.
    """
    source = corpus.Corpus(folder / "corpus")
    settings = config.Config.model_validate({"version": "0.5"})
    with pytest.raises(errors.Invalid, match="none or full"):
        smoke.run(
            source,
            "shop",
            settings,
            agent.Agent(Caller().converse),
            folder / "w",
            ("ablated", 1),
        )
