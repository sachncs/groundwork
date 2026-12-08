# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Speaker: one turn of a model that may call function tools.

The agent arm holds a conversation with the solving model: the model
reads the question, calls retrieval's steps as tools, reads what they
answer, and ends with its SQL. A speaker takes one turn of it. It is
handed the conversation so far and the tools it may call, and gives
back the model's turn: text, or the calls it makes. It never runs a
tool; the agent's loop does, so the loop alone decides what a call
may cost and when the conversation ends.

A conversation is a list of turns, each the user's message, the
model's turn or a tool's answer to one call, in order. Its values
are plain, so a memo can key a reply on the whole conversation.

Speaker reaches the model through Google ADK: each tool, a Python
callable, becomes an ADK FunctionTool whose declaration, read from
its signature and docstring, is what the model sees; the turns
become ADK contents, each call and its answer paired by a number
counted from the start, so the same conversation is always sent the
same way. The model is one ADK takes: a model string on Vertex, or
ADK's own model class, which carries a local model's endpoint and
its per-call deadline. The reply cap goes out as the maximum output
tokens, and the turn is abandoned past the deadline. A deadline that
passes, or a provider's or its transport's exception, is raised as a
groundwork.core.errors.Error, as build.model raises it; any other
exception is a bug in the code and is raised as it is.

ADK is an optional extra, so it is imported on first use through an
injected loader; tests pass stand-in modules.

For example:

    >>> from groundwork.evaluation.bridge import speaker
    >>> call = speaker.Call("search", {"query": "late orders"})
    >>> turn = speaker.Turn(speaker.MODEL, calls=(call,))
    >>> speaker.encode(turn)["calls"]
    [{'name': 'search', 'arguments': {'query': 'late orders'}}]
    >>> speaker.decode(speaker.encode(turn)) == turn
    True
"""

import asyncio
import dataclasses
import importlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from groundwork.build import model as models
from groundwork.core import errors

USER = "user"
MODEL = "model"
TOOL = "tool"
ROLES = (USER, MODEL, TOOL)
PREFIX = "call"

Function = Callable[..., str]
Speak = Callable[[Sequence["Turn"], Sequence[Function]], "Turn"]


@dataclasses.dataclass(frozen=True, slots=True)
class Call:
    """One tool call the model makes.

    Attributes:
        name: The tool's name.
        arguments: The arguments, by name, as JSON values.
    """

    name: str
    arguments: Mapping[str, object] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True, slots=True)
class Turn:
    """One turn of a conversation.

    Attributes:
        role: "user" for the user's message, "model" for the model's
            turn, "tool" for a tool's answer to one call.
        text: The message, the model's text or the tool's answer.
        calls: The calls the model makes in its turn, in order.
        name: For a tool's answer, the tool that answered.
    """

    role: str
    text: str = ""
    calls: tuple[Call, ...] = ()
    name: str = ""


def encode(turn: Turn) -> dict[str, object]:
    """Writes a turn as JSON values.

    Args:
        turn: The turn.

    Returns:
        Its role, text, calls and name.
    """
    return {
        "role": turn.role,
        "text": turn.text,
        "calls": [
            {"name": call.name, "arguments": dict(call.arguments)}
            for call in turn.calls
        ],
        "name": turn.name,
    }


def decode(found: Mapping[str, Any]) -> Turn:
    """Reads a turn back from what encode wrote.

    Args:
        found: The JSON values.

    Returns:
        The turn.

    Raises:
        groundwork.core.errors.Invalid: The role is unknown.
    """
    role = str(found.get("role", ""))
    if role not in ROLES:
        raise errors.Invalid(f"a turn's role is one of {ROLES}, not {role!r}")
    return Turn(
        role=role,
        text=str(found.get("text") or ""),
        calls=tuple(
            Call(str(call["name"]), dict(call.get("arguments") or {}))
            for call in found.get("calls") or ()
        ),
        name=str(found.get("name") or ""),
    )


class Speaker:
    """Takes a model's turn through ADK, its tools declared to it.

    Attributes:
        model: The model: a model string such as a Gemini model, or a
            model ADK takes, such as a LiteLlm.
        name: The model's name, for people and for memo keys.
        temperature: The sampling temperature of every turn.
        reply: The most tokens one turn may hold; None leaves the
            provider's default.
        deadline: The most seconds one turn may take; None waits as
            long as the provider does.
        loader: Imports a module by its dotted name.
    """

    def __init__(
        self,
        model: Any,
        name: str,
        temperature: float = 0.0,
        reply: int | None = None,
        deadline: float | None = None,
        loader: Callable[[str], Any] = importlib.import_module,
    ) -> None:
        """Creates the speaker; nothing is imported yet.

        Args:
            model: The model ADK takes.
            name: The model's name.
            temperature: The sampling temperature.
            reply: The most tokens one turn may hold, if capped.
            deadline: The most seconds one turn may take, if any.
            loader: Imports a module by its dotted name.
        """
        self.model = model
        self.name = name
        self.temperature = temperature
        self.reply = reply
        self.deadline = deadline
        self.loader = loader

    def __call__(
        self, turns: Sequence[Turn], tools: Sequence[Function]
    ) -> Turn:
        """Takes the model's next turn.

        Args:
            turns: The conversation so far, the user's message first.
            tools: The tools the model may call; none to have it
                answer in text.

        Returns:
            The model's turn: its text, and the calls it makes.

        Raises:
            groundwork.core.errors.Error: The provider's client or its
                transport failed, or the model ran past the deadline.
            Exception: Any other exception, a bug, raised as it is.
        """
        turn = asyncio.wait_for(self.turn(turns, tools), self.deadline)
        try:
            return asyncio.run(turn)
        except TimeoutError as error:
            limit = self.deadline
            within = "in time" if limit is None else f"within {limit:g}s"
            raise errors.Error(f"the model gave no reply {within}") from error
        except errors.Error:
            raise
        except Exception as error:
            if not models.external(error):
                raise
            raise models.fault(error) from error

    def contents(self, turns: Sequence[Turn]) -> list[Any]:
        """Writes a conversation as ADK contents.

        Each call is numbered from the start, and the answers that
        follow a model's turn are sent together, as the user's, each
        with the number of the call it answers.

        Args:
            turns: The conversation.

        Returns:
            The genai Content of each turn, the answers to one turn's
            calls joined.
        """
        types = self.loader("google.genai.types")
        found: list[Any] = []
        called: list[str] = []
        answered = 0
        previous = ""
        for turn in turns:
            if turn.role == TOOL:
                ident = called[answered] if answered < len(called) else ""
                answered += 1
                part = types.Part(
                    function_response=types.FunctionResponse(
                        id=ident,
                        name=turn.name,
                        response={"result": turn.text},
                    )
                )
                if previous == TOOL:
                    found[-1].parts.append(part)
                else:
                    found.append(types.Content(role=USER, parts=[part]))
                previous = TOOL
                continue
            previous = turn.role
            parts = [types.Part(text=turn.text)] if turn.text else []
            for call in turn.calls:
                called.append(f"{PREFIX}{len(called) + 1}")
                parts.append(
                    types.Part(
                        function_call=types.FunctionCall(
                            id=called[-1],
                            name=call.name,
                            args=dict(call.arguments),
                        )
                    )
                )
            found.append(types.Content(role=turn.role, parts=parts))
        return found

    def llm(self) -> Any:
        """Gives the ADK model the turn is sent to.

        Returns:
            The model itself, or for a model string, the model ADK's
            registry makes of it.
        """
        if not isinstance(self.model, str):
            return self.model
        registry = self.loader("google.adk.models.registry")
        return registry.LLMRegistry.new_llm(self.model)

    async def turn(
        self, turns: Sequence[Turn], tools: Sequence[Function]
    ) -> Turn:
        """Sends the conversation and reads the model's turn.

        Args:
            turns: The conversation so far.
            tools: The tools the model may call.

        Returns:
            The model's turn: the text of its answer parts, skipping
            thoughts, and each call it makes.

        Raises:
            groundwork.core.errors.Error: The model answered with an
                error, or with nothing.
        """
        requests = self.loader("google.adk.models.llm_request")
        functions = self.loader("google.adk.tools.function_tool")
        types = self.loader("google.genai.types")
        generation: dict[str, Any] = {"temperature": self.temperature}
        if self.reply is not None:
            generation["max_output_tokens"] = self.reply
        model = self.llm()
        request = requests.LlmRequest(
            model=getattr(model, "model", None),
            contents=self.contents(turns),
            config=types.GenerateContentConfig(**generation),
        )
        request.append_tools([functions.FunctionTool(tool) for tool in tools])
        last = None
        async for response in model.generate_content_async(request):
            last = response
        content = getattr(last, "content", None)
        if content is None:
            message = getattr(last, "error_message", None) or "no content"
            raise errors.Error(f"the model failed: {message}")
        return read(content)


def read(content: Any) -> Turn:
    """Reads the model's turn from the content it answered with.

    Args:
        content: A genai Content.

    Returns:
        The turn: its answer text, thoughts skipped, and its calls.
    """
    texts: list[str] = []
    calls: list[Call] = []
    for part in getattr(content, "parts", None) or []:
        call = getattr(part, "function_call", None)
        if call is not None:
            calls.append(Call(str(call.name), dict(call.args or {})))
        elif getattr(part, "text", None) and not getattr(
            part, "thought", False
        ):
            texts.append(part.text)
    return Turn(MODEL, "".join(texts), tuple(calls))
