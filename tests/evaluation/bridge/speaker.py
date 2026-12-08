# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: one turn of a model with tools, through stand-in ADK modules."""

import asyncio
import types
from collections.abc import AsyncIterator
from typing import Any

import pytest

from groundwork.core import errors
from groundwork.evaluation.bridge import speaker

QUESTION = speaker.Turn(speaker.USER, "Which orders are late?")


def search(query: str) -> str:
    """Finds notes.

    Args:
        query: Words.

    Returns:
        Nothing found.
    """
    return f"nothing found for {query}"


class Request:
    """Stands in for ADK's LlmRequest, keeping what it is handed.

    Attributes:
        model: The model's name.
        contents: The conversation, as contents.
        config: The generation settings.
        tools: The tools appended.
    """

    def __init__(self, model: Any, contents: Any, config: Any) -> None:
        """Keeps the request.

        Args:
            model: The model's name.
            contents: The contents.
            config: The settings.
        """
        self.model = model
        self.contents = contents
        self.config = config
        self.tools: list[Any] = []

    def append_tools(  # pylint: disable=invalid-name
        self, tools: list[Any]
    ) -> None:
        """Keeps the tools.

        Args:
            tools: The FunctionTools.
        """
        self.tools += tools


class Llm:
    """Stands in for an ADK model, answering with set responses.

    Attributes:
        model: The model's name.
        responses: What each turn answers with, in order.
        requests: Every request it was sent.
        delay: Seconds each turn waits before it answers.
    """

    def __init__(self, responses: list[Any], delay: float = 0.0) -> None:
        """Readies the model.

        Args:
            responses: What it answers with.
            delay: Seconds each turn waits.
        """
        self.model = "fake-model"
        self.responses = responses
        self.requests: list[Request] = []
        self.delay = delay

    async def generate_content_async(  # pylint: disable=invalid-name
        self, request: Request
    ) -> AsyncIterator[Any]:
        """Answers one request.

        Args:
            request: The request.

        Yields:
            The set responses, after the delay.
        """
        self.requests.append(request)
        await asyncio.sleep(self.delay)
        for response in self.responses:
            if isinstance(response, Exception):
                raise response
            yield response


def namespace(**members: Any) -> Any:
    """Builds a stand-in module or value.

    Args:
        **members: Its attributes.

    Returns:
        The namespace.
    """
    return types.SimpleNamespace(**members)


def content(role: str = "user", parts: list[Any] | None = None) -> Any:
    """Stands in for a genai Content.

    Args:
        role: Its role.
        parts: Its parts.

    Returns:
        The content.
    """
    return namespace(role=role, parts=list(parts or []))


def loader(llm: Llm, made: list[str] | None = None) -> Any:
    """Builds the stand-in modules a turn imports.

    Args:
        llm: The model the registry makes of any model string.
        made: Collects each model string the registry is asked for.

    Returns:
        A loader over the modules.
    """

    def make(name: str) -> Llm:
        """Makes the model for a string.

        Args:
            name: The model string.

        Returns:
            The model.
        """
        if made is not None:
            made.append(name)
        return llm

    modules = {
        "google.genai.types": namespace(
            GenerateContentConfig=namespace,
            Content=content,
            Part=namespace,
            FunctionCall=namespace,
            FunctionResponse=namespace,
        ),
        "google.adk.models.llm_request": namespace(LlmRequest=Request),
        "google.adk.models.registry": namespace(
            LLMRegistry=namespace(new_llm=make)
        ),
        "google.adk.tools.function_tool": namespace(
            FunctionTool=lambda function: ("tool", function.__name__)
        ),
    }
    return modules.__getitem__


def answer(*parts: Any) -> Any:
    """Builds a model response holding some parts.

    Args:
        *parts: The parts.

    Returns:
        The response.
    """
    return namespace(content=namespace(parts=list(parts)))


def test_turn() -> None:
    """A turn sends the conversation and reads text and calls back."""
    call = namespace(
        function_call=namespace(name="search", args={"query": "x"})
    )
    llm = Llm(
        [
            answer(namespace(text="partial")),
            answer(
                namespace(text="thinking", thought=True),
                namespace(text="Looking."),
                call,
            ),
        ]
    )
    made: list[str] = []
    voice = speaker.Speaker(
        "gemini-x", "gemini-x", 0.0, 64, 5.0, loader(llm, made)
    )
    turns = [
        QUESTION,
        speaker.Turn(
            speaker.MODEL,
            "Reading.",
            (speaker.Call("search", {"query": "late"}), speaker.Call("x")),
        ),
        speaker.Turn(speaker.TOOL, "one", name="search"),
        speaker.Turn(speaker.TOOL, "two", name="x"),
        speaker.Turn(speaker.MODEL, calls=(speaker.Call("search"),)),
        speaker.Turn(speaker.TOOL, "three", name="search"),
        speaker.Turn(speaker.TOOL, "stray", name="search"),
    ]
    turn = voice(turns, [search])
    assert turn == speaker.Turn(
        speaker.MODEL, "Looking.", (speaker.Call("search", {"query": "x"}),)
    )
    assert made == ["gemini-x"]
    sent = llm.requests[0]
    assert sent.config.temperature == 0.0
    assert sent.config.max_output_tokens == 64
    assert sent.tools == [("tool", "search")]
    roles = [each.role for each in sent.contents]
    assert roles == ["user", "model", "user", "model", "user"]
    answers = sent.contents[2].parts
    assert [part.function_response.id for part in answers] == [
        "call1",
        "call2",
    ]
    assert answers[1].function_response.response == {"result": "two"}
    calls = sent.contents[1].parts
    assert calls[0].text == "Reading."
    assert calls[1].function_call.id == "call1"
    last = sent.contents[4].parts
    assert [part.function_response.id for part in last] == ["call3", ""]


def test_model() -> None:
    """A model ADK takes is used as it is, uncapped."""
    llm = Llm([answer(namespace(text="SELECT 1"))])
    voice = speaker.Speaker(llm, "local", loader=loader(Llm([])))
    assert voice([QUESTION], []).text == "SELECT 1"
    assert not hasattr(llm.requests[0].config, "max_output_tokens")


def test_failures() -> None:
    """Every way a model fails is raised as an Error; a bug is not."""
    empty = speaker.Speaker(
        Llm([namespace(content=None, error_message="quota")]),
        "m",
        loader=loader(Llm([])),
    )
    with pytest.raises(errors.Error, match="quota"):
        empty([QUESTION], [])
    silent = speaker.Speaker(Llm([]), "m", loader=loader(Llm([])))
    with pytest.raises(errors.Error, match="no content"):
        silent([QUESTION], [])
    broken = speaker.Speaker(
        Llm([ConnectionError("refused")]), "m", loader=loader(Llm([]))
    )
    with pytest.raises(errors.Error, match="ConnectionError: refused"):
        broken([QUESTION], [])
    buggy = speaker.Speaker(
        Llm([KeyError("parts")]), "m", loader=loader(Llm([]))
    )
    with pytest.raises(KeyError, match="parts"):
        buggy([QUESTION], [])
    slow = speaker.Speaker(
        Llm([], delay=1.0), "m", deadline=0.01, loader=loader(Llm([]))
    )
    with pytest.raises(errors.Error, match="within 0.01s"):
        slow([QUESTION], [])
    invalid = speaker.Speaker(
        Llm([errors.Invalid("bad")]), "m", loader=loader(Llm([]))
    )
    with pytest.raises(errors.Invalid, match="bad"):
        invalid([QUESTION], [])


def test_codec() -> None:
    """A turn written as JSON values reads back the same."""
    turn = speaker.Turn(speaker.TOOL, "found", name="values")
    assert speaker.decode(speaker.encode(turn)) == turn
    assert speaker.decode({"role": "user"}) == speaker.Turn(speaker.USER)
    with pytest.raises(errors.Invalid, match="role"):
        speaker.decode({"role": "system"})
    assert speaker.read(namespace(parts=None)) == speaker.Turn(speaker.MODEL)
