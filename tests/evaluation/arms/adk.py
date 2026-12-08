# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the ADK adapter, against fake ADK modules."""

import asyncio
import json
import types
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.arms import adk
from groundwork.evaluation.arms import agent
from tests.evaluation.arms import QUESTION

Reply = Callable[[str], list[Any]]


def part(**fields: Any) -> types.SimpleNamespace:
    """Builds an event part with every field ADK may set.

    Args:
        **fields: The fields that are set.

    Returns:
        The part.
    """
    found: dict[str, Any] = {
        "text": None,
        "thought": False,
        "function_call": None,
        "function_response": None,
    }
    found.update(fields)
    return types.SimpleNamespace(**found)


def event(author: str, *parts: Any, partial: bool = False) -> Any:
    """Builds an event.

    Args:
        author: Who wrote it, "user" or the agent's name.
        *parts: Its parts.
        partial: True for a streaming fragment.

    Returns:
        The event.
    """
    content = types.SimpleNamespace(role=author, parts=list(parts))
    return types.SimpleNamespace(
        author=author, content=content, partial=partial
    )


def call(ident: str | None, name: str, args: dict[str, Any]) -> Any:
    """Builds a function call part.

    Args:
        ident: The call id.
        name: The tool's name.
        args: The arguments.

    Returns:
        The part.
    """
    found = types.SimpleNamespace(id=ident, name=name, args=args)
    return part(function_call=found)


def response(ident: str | None, name: str, answer: Any) -> Any:
    """Builds a function response part.

    Args:
        ident: The call id it answers.
        name: The tool's name.
        answer: The raw response.

    Returns:
        The part.
    """
    found = types.SimpleNamespace(id=ident, name=name, response=answer)
    return part(function_response=found)


def answering(text: str) -> list[Any]:
    """Replies to a question with a search, a query and a final text.

    Args:
        text: The user's message.

    Returns:
        The agent's events.
    """
    rows = json.dumps({"rows": [[42]], "job": "j1", "bytes": 5})
    return [
        event("subject", call("c1", "search", {"query": text})),
        event(
            "subject",
            response(
                "c1",
                "search",
                {"structuredContent": {"hits": [{"path": "sales/orders"}]}},
            ),
        ),
        event("subject", call(None, "query", {"source": "warehouse"})),
        event(
            "subject",
            response(
                None,
                "query",
                {"content": [{"type": "text", "text": rows}]},
            ),
        ),
        event("subject", part(text="thinking", thought=True)),
        event("subject", part(text="There were "), partial=True),
        event("subject", part(text="There were "), part(text="42.")),
    ]


class World:
    """Fake ADK, genai and simulator modules that record their use.

    Attributes:
        reply: Gives the agent's events for one user message.
        messages: The scripted simulator messages, None to stop.
        built: What each constructor was called with, by class name.
        closed: True once the toolset was closed.
        delay: Seconds each agent turn takes.
        failure: An exception each agent turn raises, if any.
    """

    def __init__(
        self,
        reply: Reply = answering,
        messages: tuple[str | None, ...] = (),
    ) -> None:
        """Creates the world.

        Args:
            reply: Gives the agent's events for one user message.
            messages: The simulator's messages, in order.
        """
        self.reply = reply
        self.messages = list(messages)
        self.built: dict[str, Any] = {}
        self.closed = False
        self.delay = 0.0
        self.failure: Exception | None = None

    def record(self, name: str) -> Callable[..., Any]:
        """Builds a constructor that records its arguments.

        Args:
            name: The class name it stands for.

        Returns:
            The constructor.
        """

        def build(**arguments: Any) -> types.SimpleNamespace:
            """Records and returns the arguments.

            Args:
                **arguments: The constructor's arguments.

            Returns:
                A namespace of the arguments.
            """
            self.built[name] = arguments
            return types.SimpleNamespace(**arguments)

        return build

    def load(self, name: str) -> Any:
        """Imports a fake module.

        Args:
            name: The module's name.

        Returns:
            The fake module.
        """
        world = self

        class Toolset:
            """A fake McpToolset."""

            def __init__(self, **arguments: Any) -> None:
                """Records the arguments.

                Args:
                    **arguments: The constructor's arguments.
                """
                world.built["McpToolset"] = arguments

            async def close(self) -> None:
                """Marks the toolset closed."""
                world.closed = True

        async def follow(events: list[Any]) -> Any:
            """Gives the simulator's next scripted message.

            Args:
                events: The session's events so far.

            Returns:
                The reply, whose user_message is None to stop.
            """
            world.built.setdefault("seen", []).append(len(events))
            text = world.messages.pop(0) if world.messages else None
            message = None
            if text is not None:
                message = types.SimpleNamespace(parts=[part(text=text)])
            return types.SimpleNamespace(user_message=message)

        def simulator(**arguments: Any) -> types.SimpleNamespace:
            """Builds a fake LlmBackedUserSimulator.

            Args:
                **arguments: The constructor's arguments.

            Returns:
                The simulator.
            """
            world.built["LlmBackedUserSimulator"] = arguments
            return types.SimpleNamespace(get_next_user_message=follow)

        modules = {
            "google.adk.tools.mcp_tool": types.SimpleNamespace(
                McpToolset=Toolset,
                StreamableHTTPConnectionParams=self.record("Params"),
            ),
            "google.adk.agents": types.SimpleNamespace(
                LlmAgent=self.record("LlmAgent")
            ),
            "google.adk.runners": types.SimpleNamespace(
                InMemoryRunner=lambda **arguments: Runner(self).face()
            ),
            "google.genai.types": types.SimpleNamespace(
                Content=self.record("Content"),
                Part=self.record("Part"),
                GenerateContentConfig=self.record("GenerateContentConfig"),
            ),
            "google.adk.evaluation.conversation_scenarios": (
                types.SimpleNamespace(
                    ConversationScenario=self.record("ConversationScenario")
                )
            ),
            "google.adk.evaluation.simulation.llm_backed_user_simulator": (
                types.SimpleNamespace(
                    LlmBackedUserSimulator=simulator,
                    LlmBackedUserSimulatorConfig=self.record("Config"),
                )
            ),
        }
        return modules[name]


class Runner:
    """A fake InMemoryRunner with an in-memory session.

    Attributes:
        world: The world it belongs to.
        events: The session's events.
        turns: The user messages it was given.
    """

    def __init__(self, world: World) -> None:
        """Creates the runner.

        Args:
            world: The world it belongs to.
        """
        self.world = world
        self.events: list[Any] = []
        self.turns: list[str] = []
        world.built["runner"] = self

    def face(self) -> types.SimpleNamespace:
        """Presents the runner under ADK's names.

        Returns:
            A namespace with run_async and a session_service.
        """
        service = types.SimpleNamespace(
            create_session=self.create, get_session=self.fetch
        )
        return types.SimpleNamespace(
            session_service=service, run_async=self.run
        )

    async def create(self, **arguments: str) -> Any:
        """Creates the session.

        Args:
            **arguments: The app's name and the user's id.

        Returns:
            The session.
        """
        assert arguments == {"app_name": adk.APP, "user_id": adk.USER}
        return types.SimpleNamespace(id="s1")

    async def fetch(self, **arguments: str) -> Any:
        """Reads the session.

        Args:
            **arguments: The app's name, the user's id and the
                session's id.

        Returns:
            The session with its events.
        """
        assert arguments["session_id"] == "s1"
        return types.SimpleNamespace(events=list(self.events))

    async def run(self, **arguments: Any) -> AsyncIterator[Any]:
        """Runs one agent turn.

        Args:
            **arguments: The user's id, the session's id and the new
                message.

        Yields:
            The agent's events.

        Raises:
            Exception: The world's failure, when set.
        """
        assert arguments["session_id"] == "s1"
        await asyncio.sleep(self.world.delay)
        if self.world.failure is not None:
            raise self.world.failure
        text = arguments["new_message"].parts[0].text
        self.turns.append(text)
        self.events.append(event("user", part(text=text)))
        for found in self.world.reply(text):
            self.events.append(found)
            yield found


def test_conversation() -> None:
    """One question becomes one turn over the bearer-token toolset."""
    world = World()
    converse = adk.Adk("gemini-x", load=world.load)
    transcript = converse("How many orders?", None, "http://mcp", "secret")
    assert transcript.text == "There were 42."
    assert transcript.calls == (
        agent.Call(
            name="search",
            arguments={"query": "How many orders?"},
            result={"hits": [{"path": "sales/orders"}]},
        ),
        agent.Call(
            name="query",
            arguments={"source": "warehouse"},
            result={"rows": [[42]], "job": "j1", "bytes": 5},
        ),
    )
    assert world.built["Params"] == {
        "url": "http://mcp",
        "headers": {"Authorization": "Bearer secret"},
    }
    assert world.built["LlmAgent"]["model"] == "gemini-x"
    assert world.built["LlmAgent"]["instruction"] == adk.INSTRUCTION
    assert world.built["runner"].turns == ["How many orders?"]
    assert world.closed
    assert "generate_content_config" not in world.built["LlmAgent"]


def test_temperature() -> None:
    """A set temperature reaches the agent; any model object is kept."""
    world = World()
    local = ("litellm", "ollama_chat/local")
    converse = adk.Adk(local, load=world.load, temperature=0.0)
    converse("How many orders?", None, "http://mcp", "secret")
    assert world.built["LlmAgent"]["model"] == local
    assert world.built["GenerateContentConfig"] == {"temperature": 0.0}
    made = adk.default(local, 0.0).converse
    assert isinstance(made, adk.Adk) and made.temperature == 0.0


def test_scenario() -> None:
    """The simulator writes every user message until it stops."""
    world = World(messages=("PAT?", "Consolidated, please.", None))
    scenario = values.Scenario(opening="PAT?", intent="consolidated")
    converse = adk.Adk("gemini-x", load=world.load)
    converse("ignored", scenario, "http://mcp", "t")
    assert world.built["ConversationScenario"] == {
        "starting_prompt": "PAT?",
        "conversation_plan": "consolidated",
    }
    assert world.built["Config"] == {"model": "gemini-x"}
    assert world.built["runner"].turns == ["PAT?", "Consolidated, please."]
    assert world.built["seen"] == [0, 8, 16]
    capped = World(messages=("a", "b", "c"))
    adk.Adk("gemini-x", turns=2, load=capped.load)("q", scenario, "u", "t")
    assert capped.built["runner"].turns == ["a", "b"]


def test_timeout() -> None:
    """A conversation past its timeout fails; the tools still close."""
    world = World()
    world.delay = 1.0
    converse = adk.Adk("gemini-x", timeout=0.01, load=world.load)
    with pytest.raises(errors.Error, match="timed out"):
        converse("q", None, "http://mcp", "t")
    assert world.closed


def test_failure() -> None:
    """Any agent failure becomes a Groundwork error."""
    world = World()
    world.failure = RuntimeError("quota")
    with pytest.raises(errors.Error, match="the agent failed.*quota"):
        adk.Adk("gemini-x", load=world.load)("q", None, "u", "t")
    assert world.closed
    world.failure = errors.Denial("no")
    with pytest.raises(errors.Denial):
        adk.Adk("gemini-x", load=world.load)("q", None, "u", "t")


def test_result() -> None:
    """MCP responses normalize to plain result mappings."""
    assert adk.result([1]) == {"result": [1]}
    assert adk.result({"rows": []}) == {"rows": []}
    text = [{"type": "text", "text": "Denial: no access"}]
    assert adk.result({"content": text, "isError": True}) == {
        "text": "Denial: no access",
        "error": "Denial: no access",
    }
    listed = [{"type": "text", "text": "[1, 2]"}, "junk"]
    assert adk.result({"content": listed}) == {"result": [1, 2]}
    assert adk.result({"isError": True}) == {
        "isError": True,
        "error": "the tool failed",
    }


def test_transcribe() -> None:
    """Unanswered calls keep an empty result; user text is ignored."""
    events = [
        event("user", part(text="Hi")),
        event("subject", call("a", "concept", {"id": "x"})),
        event("subject", call("b", "concept", {"id": "y"})),
        event("subject", response("b", "concept", {"path": "y"})),
        event("subject", response("z", "concept", {"path": "z"})),
        types.SimpleNamespace(author="subject", content=None),
    ]
    transcript = adk.transcribe(events)
    assert transcript.text == ""
    assert [found.result for found in transcript.calls] == [{}, {"path": "y"}]
    assert adk.words(None) == ""


def test_default() -> None:
    """The default agent converses through ADK."""
    subject = adk.default("gemini-x")
    assert isinstance(subject.converse, adk.Adk)
    assert subject.converse.model == "gemini-x"
    world = World()
    subject = agent.Agent(adk.Adk("gemini-x", load=world.load))
    answer = subject.answer(QUESTION, "http://mcp", "t")
    assert answer.numbers == (42.0,)
    assert answer.concepts == ("sales/orders",)
    assert answer.receipts[0].job == "j1"
