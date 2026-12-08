# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""ADK: the adapter that runs a real agent over the MCP tools.

This is the one module that knows the Agent Development Kit. Each
conversation builds a fresh LlmAgent whose only tools are an
McpToolset reaching the arm's endpoint over streamable HTTP with the
principal's bearer token, runs it in its own in-memory session, and
turns the events into a transcript. A question with a scenario is
carried by ADK's user simulator, which plays the user from the
scenario's opening and hidden intent.

ADK is an optional extra, so it is imported on first use through an
injected loader; tests pass fake modules instead. Any failure or a
timeout becomes a groundwork.core.errors.Error, which the harness
records as a failing verdict.

For example:

    >>> from groundwork.evaluation.arms import adk
    >>> adk.transcribe([]).text
    ''
    >>> adk.result({"content": [{"type": "text", "text": '{"n": 1}'}]})
    {'n': 1}
"""

import asyncio
import importlib
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.arms import agent

APP = "groundwork"
USER = "subject"
TIMEOUT = 300.0
TURNS = 8
INSTRUCTION = (
    "Answer the user's question only from these tools. Search for"
    " concepts, read a concept before using its data, and compute every"
    " number with the query or metric tool, never in your head. State"
    " numbers exactly as the tools returned them. When no visible"
    " concept covers the question, reply: Not available from these"
    " sources."
)


def decode(text: str) -> dict[str, object]:
    """Reads the text a tool returned as a mapping.

    Args:
        text: The tool's text content.

    Returns:
        The decoded JSON object; other JSON under "result"; text that
        is not JSON under "text".
    """
    try:
        found = json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}
    if isinstance(found, dict):
        return found
    return {"result": found}


def result(response: object) -> dict[str, object]:
    """Normalizes an MCP tool response into a plain result mapping.

    An MCP response carries "structuredContent", or "content" parts
    whose text is usually JSON, and "isError" when the tool failed.

    Args:
        response: The function response ADK recorded.

    Returns:
        The result; a failed call holds its message under "error".
    """
    if not isinstance(response, Mapping):
        return {"result": response}
    structured = response.get("structuredContent")
    content = response.get("content")
    message = ""
    if isinstance(content, list):
        message = "".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, Mapping)
        )
    if isinstance(structured, Mapping):
        found = dict(structured)
    elif isinstance(content, list):
        found = decode(message)
    else:
        found = dict(response)
    if response.get("isError"):
        found.setdefault("error", message or "the tool failed")
    return found


def settle(
    opened: list[list[Any]], ident: object, name: str, answer: object
) -> None:
    """Attaches a tool response to the call it answers.

    The call is matched by its id, or else by the first unanswered
    call of the same tool. The matched entry is changed in place.

    Args:
        opened: The calls so far, each [id, name, arguments, result].
        ident: The response's call id, possibly None.
        name: The tool's name.
        answer: The raw response.
    """
    for entry in opened:
        if entry[3] is not None:
            continue
        if (ident and entry[0] == ident) or (not ident and entry[1] == name):
            entry[3] = result(answer)
            return


def transcribe(events: Sequence[Any]) -> agent.Transcript:
    """Turns ADK events into a transcript.

    Args:
        events: The session's events, in order.

    Returns:
        The last text the agent sent and every tool call with its
        result; a call that never got a response has an empty result.
    """
    opened: list[list[Any]] = []
    text = ""
    for event in events:
        content = getattr(event, "content", None)
        parts = getattr(content, "parts", None) or []
        spoken: list[str] = []
        for part in parts:
            call = getattr(part, "function_call", None)
            response = getattr(part, "function_response", None)
            if call is not None:
                opened.append(
                    [call.id, call.name, dict(call.args or {}), None]
                )
            elif response is not None:
                settle(opened, response.id, response.name, response.response)
            elif getattr(part, "text", None) and not getattr(
                part, "thought", False
            ):
                spoken.append(part.text)
        author = getattr(event, "author", "")
        partial = getattr(event, "partial", False)
        if spoken and author != "user" and not partial:
            text = "".join(spoken)
    return agent.Transcript(
        text=text,
        calls=tuple(
            agent.Call(name=name, arguments=arguments, result=found or {})
            for _, name, arguments, found in opened
        ),
    )


def words(content: object) -> str:
    """Reads the text of a message the user simulator wrote.

    Args:
        content: A genai Content, or None when the simulator stops.

    Returns:
        The text, or an empty string.
    """
    parts = getattr(content, "parts", None) or []
    return "".join(getattr(part, "text", None) or "" for part in parts)


class Adk:
    """Holds conversations with an ADK agent over the MCP tools.

    An instance is the converse callable an agent.Agent takes.

    Attributes:
        model: The model the agent and the user simulator run on: a
            model string such as "gemini-x", or a model ADK takes,
            such as a LiteLlm.
        instruction: The agent's instruction.
        timeout: Seconds one conversation may take.
        turns: The most user messages one conversation may hold.
        load: Imports a module by name; importlib.import_module.
        temperature: The agent's sampling temperature; None leaves
            the model's default.
    """

    def __init__(
        self,
        model: Any,
        instruction: str = INSTRUCTION,
        timeout: float = TIMEOUT,
        turns: int = TURNS,
        load: Callable[[str], Any] = importlib.import_module,
        temperature: float | None = None,
    ) -> None:
        """Creates the adapter; nothing is imported yet.

        Args:
            model: The model the agent and simulator run on.
            instruction: The agent's instruction.
            timeout: Seconds one conversation may take.
            turns: The most user messages one conversation may hold.
            load: Imports a module by name.
            temperature: The agent's sampling temperature, if set.
        """
        self.model = model
        self.temperature = temperature
        self.instruction = instruction
        self.timeout = timeout
        self.turns = turns
        self.load = load

    def __call__(
        self,
        text: str,
        scenario: values.Scenario | None,
        endpoint: str,
        token: str,
    ) -> agent.Transcript:
        """Holds one conversation and returns its transcript.

        Args:
            text: The question.
            scenario: The plan the user simulator follows, if any.
            endpoint: The MCP server's streamable HTTP URL.
            token: The principal's bearer token for the server.

        Returns:
            The transcript.

        Raises:
            groundwork.core.errors.Error: The agent failed or ran past
                the timeout.
        """
        talk = self.talk(text, scenario, endpoint, token)
        try:
            return asyncio.run(asyncio.wait_for(talk, self.timeout))
        except TimeoutError as error:
            raise errors.Error(
                f"the agent timed out after {self.timeout:g}s"
            ) from error
        except errors.Error:
            raise
        except Exception as error:
            raise errors.Error(f"the agent failed: {error!r}") from error

    def toolset(self, endpoint: str, token: str) -> Any:
        """Builds the MCP toolset the agent's tools come from.

        Args:
            endpoint: The MCP server's streamable HTTP URL.
            token: The principal's bearer token.

        Returns:
            An ADK McpToolset.
        """
        mcp = self.load("google.adk.tools.mcp_tool")
        params = mcp.StreamableHTTPConnectionParams(
            url=endpoint, headers={"Authorization": f"Bearer {token}"}
        )
        return mcp.McpToolset(connection_params=params)

    def runner(self, toolset: Any) -> Any:
        """Builds a runner for a fresh agent with only these tools.

        Args:
            toolset: The MCP toolset.

        Returns:
            An ADK InMemoryRunner.
        """
        agents = self.load("google.adk.agents")
        runners = self.load("google.adk.runners")
        options: dict[str, Any] = {}
        if self.temperature is not None:
            types = self.load("google.genai.types")
            options["generate_content_config"] = types.GenerateContentConfig(
                temperature=self.temperature
            )
        subject = agents.LlmAgent(
            name=USER,
            model=self.model,
            instruction=self.instruction,
            tools=[toolset],
            **options,
        )
        return runners.InMemoryRunner(agent=subject, app_name=APP)

    def simulator(self, scenario: values.Scenario) -> Any:
        """Builds ADK's user simulator for a scenario.

        Args:
            scenario: The opening and the hidden intent.

        Returns:
            An ADK LlmBackedUserSimulator.
        """
        scenarios = self.load("google.adk.evaluation.conversation_scenarios")
        simulation = self.load(
            "google.adk.evaluation.simulation.llm_backed_user_simulator"
        )
        plan = scenarios.ConversationScenario(
            starting_prompt=scenario.opening,
            conversation_plan=scenario.intent,
        )
        config = simulation.LlmBackedUserSimulatorConfig(model=self.model)
        return simulation.LlmBackedUserSimulator(
            config=config, conversation_scenario=plan
        )

    def message(self, text: str) -> Any:
        """Wraps text as the user's message.

        Args:
            text: The message.

        Returns:
            A genai Content with the user role.
        """
        types = self.load("google.genai.types")
        return types.Content(role="user", parts=[types.Part(text=text)])

    async def talk(
        self,
        text: str,
        scenario: values.Scenario | None,
        endpoint: str,
        token: str,
    ) -> agent.Transcript:
        """Runs the conversation in a fresh session.

        Without a scenario the question is the only user message.
        With one, the simulator writes every user message, starting
        from the opening, until it stops or the turns run out. The
        toolset is closed however the conversation ends.

        Args:
            text: The question.
            scenario: The plan the user simulator follows, if any.
            endpoint: The MCP server's streamable HTTP URL.
            token: The principal's bearer token.

        Returns:
            The transcript of the session's events.
        """
        toolset = self.toolset(endpoint, token)
        try:
            runner = self.runner(toolset)
            service = runner.session_service
            session = await service.create_session(app_name=APP, user_id=USER)
            simulator = self.simulator(scenario) if scenario else None
            events: list[Any] = []
            message = text
            for _ in range(self.turns):
                if simulator is not None:
                    reply = await simulator.get_next_user_message(events)
                    message = words(getattr(reply, "user_message", None))
                    if not message:
                        break
                async for _ in runner.run_async(
                    user_id=USER,
                    session_id=session.id,
                    new_message=self.message(message),
                ):
                    pass
                current = await service.get_session(
                    app_name=APP, user_id=USER, session_id=session.id
                )
                events = list(current.events)
                if simulator is None:
                    break
            return transcribe(events)
        finally:
            await toolset.close()


def default(
    model: Any, temperature: float | None = None, timeout: float = TIMEOUT
) -> agent.Agent:
    """Builds the default agent: ADK over the Groundwork MCP tools.

    Args:
        model: The model the agent runs on: a model string such as a
            Gemini model, or a model ADK takes, such as a LiteLlm.
        temperature: The agent's sampling temperature, if set.
        timeout: Seconds one conversation may take.

    Returns:
        An agent whose conversations run through Adk.
    """
    return agent.Agent(Adk(model, timeout=timeout, temperature=temperature))
