# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Model: the Writer that drafts text through Google ADK.

A Model sends one prompt as one turn of an ADK LlmAgent and returns
the final response text. When a schema is given, the agent is told to
answer in that shape and the reply is checked to be a JSON object
before it is returned. Every call is recorded with the temperature
asked for and whether the model request actually carried it.

Providers follow ADK's routing. "gemini" and "claude" stay on Vertex:
the model string is passed as is, and a bare "claude-*" string routes
to Google Cloud. "anthropic" uses ADK's AnthropicLlm and "litellm"
its LiteLlm; both leave Google Cloud, so egress "deny" refuses them,
with one exception: a model served on this machine. A "litellm"
model named "ollama/..." or "ollama_chat/..." whose endpoint, when
one is set, is a loopback address is local: its prompts never leave
the machine, so egress "deny" accepts it. Its turns are pinned to
that endpoint, or to Ollama's default on localhost, so no setting in
the environment can send them elsewhere. "claude" and "anthropic"
need the anthropic package, and "litellm" the litellm package;
google-adk installs neither, so a turn without them is refused
before it starts.

An Ollama model may also be told not to think: with thinking False,
litellm sends Ollama "think": false, so the model answers at once
instead of reasoning aloud first. It may be given a context window
too, sent as Ollama's "num_ctx": Ollama loads a model with a small
window by default and silently drops the start of a longer prompt.
Other models take neither setting, and setting one for them is
refused.

Any model may be given a reply cap and a deadline. The cap is the
most tokens one reply may hold, sent as the request's maximum output
tokens, which litellm hands Ollama as "num_predict", so a runaway
generation stops instead of running on. The deadline is the most
seconds one turn may take: litellm is given it as its own timeout,
and the turn is abandoned when it passes. A deadline that passes,
or an exception of the provider's client or of its transport, is
raised as a groundwork.core.errors.Error naming the exception's
kind, so a caller that catches the family sees every failure of the
model. Any other exception is a bug in the code, never the model's
failure, and is raised as it is.

The runner that executes a turn is injected. The default, Adk,
imports google-adk only when it runs, so the library is needed only
where a real model is called.

Typical use:

    >>> from groundwork.build import model
    >>> def runner(request):
    ...     return model.Reply("Orders.", request.temperature)
    >>> writer = model.Model("gemini-x", runner=runner)
    >>> writer.write("Name the table.")
    'Orders.'
    >>> writer.runs[-1].honoured
    True
    >>> model.local("litellm", "ollama_chat/local", "http://127.0.0.1:11434")
    True
    >>> model.local("litellm", "ollama_chat/local", "http://example.com")
    False
"""

import asyncio
import dataclasses
import importlib
import ipaddress
import json
import math
import os
import re
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

import pydantic

from groundwork.core import errors

PROVIDERS = frozenset({"gemini", "claude", "anthropic", "litellm"})
CLIENTS = frozenset(
    {
        "aiohttp",
        "anthropic",
        "google",
        "grpc",
        "httpcore",
        "httpx",
        "litellm",
        "ollama",
        "openai",
        "requests",
        "urllib3",
    }
)
VERTEX = frozenset({"gemini", "claude"})
EGRESS = frozenset({"deny", "allow"})
LOCAL = ("ollama/", "ollama_chat/")
LOOPBACK = "localhost"
OLLAMA = "http://localhost:11434"
SCHEMES = frozenset({"http", "https"})
COSTS = "LITELLM_LOCAL_MODEL_COST_MAP"
APP = "groundwork"
USER = "builder"
AGENT = "writer"
INSTRUCTION = "Answer the request in full. Write only the answer."
FENCE = re.compile(r"^```[A-Za-z]*\s*(.*?)\s*```$", re.DOTALL)
SCALARS = (
    ("string", str),
    ("integer", int),
    ("number", float),
    ("boolean", bool),
)


@dataclasses.dataclass(frozen=True, slots=True)
class Request:
    """One turn a runner must execute.

    Attributes:
        provider: "gemini", "claude", "anthropic" or "litellm".
        model: The model string, as the provider names it.
        prompt: The full prompt, sent as the user's message.
        schema: The JSON schema the answer must match, if any.
        temperature: The sampling temperature to ask for.
        endpoint: The URL the provider serves the model at, if one
            is set; only "litellm" reads it.
        thinking: False to ask an Ollama model not to think, True
            to ask it to; None leaves the model's default.
        window: The context window, in tokens, to load an Ollama
            model with; None leaves Ollama's default.
        reply: The most tokens the reply may hold; None leaves the
            provider's default.
        deadline: The most seconds the turn may take; None waits
            as long as the provider does.
    """

    provider: str
    model: str
    prompt: str
    schema: Mapping[str, object] | None
    temperature: float
    endpoint: str | None = None
    thinking: bool | None = None
    window: int | None = None
    reply: int | None = None
    deadline: float | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Reply:
    """What a runner returns for one turn.

    Attributes:
        text: The final response text.
        temperature: The temperature the model request carried, or
            None when it is unknown.
    """

    text: str
    temperature: float | None


@dataclasses.dataclass(frozen=True, slots=True)
class Run:
    """The record of one call, for the build report.

    Attributes:
        provider: The provider that served the call.
        model: The model string.
        temperature: The temperature asked for.
        honoured: True when the model request carried it.
    """

    provider: str
    model: str
    temperature: float
    honoured: bool


Runner = Callable[[Request], Reply]


@dataclasses.dataclass(frozen=True, slots=True)
class Serving:
    """Where a model is served and how it is asked.

    Attributes:
        endpoint: The URL a litellm model is served at; litellm's
            own default when None.
        thinking: False to ask an Ollama model not to think, True
            to ask it to; None leaves the model's default.
        window: The context window, in tokens, to load an Ollama
            model with; None leaves Ollama's default.
        reply: The most tokens one reply may hold; None leaves the
            provider's default.
        deadline: The most seconds one turn may take; None waits as
            long as the provider does.
    """

    endpoint: str | None = None
    thinking: bool | None = None
    window: int | None = None
    reply: int | None = None
    deadline: float | None = None

    def tuned(self) -> bool:
        """Reports whether any setting only Ollama takes is set.

        Returns:
            True when thinking or window is set.
        """
        return self.thinking is not None or self.window is not None


def external(error: BaseException) -> bool:
    """Reports whether an exception is a provider's or its transport's.

    Args:
        error: The exception.

    Returns:
        True for an operating system or network error, or one whose
        class, or any class it derives from, is defined in a
        provider's client or transport package (CLIENTS); False for
        anything else, such as a bug in the code.
    """
    if isinstance(error, OSError):
        return True
    return any(
        kind.__module__.split(".", 1)[0] in CLIENTS
        for kind in type(error).__mro__
    )


def fault(error: Exception) -> errors.Error:
    """Turns a provider's or its transport's exception into an Error.

    Args:
        error: The exception, one external reports as such.

    Returns:
        The groundwork error, naming the exception's kind.
    """
    return errors.Error(f"the model failed: {type(error).__name__}: {error}")


def loopback(endpoint: str) -> bool:
    """Reports whether a URL names this machine.

    Args:
        endpoint: The URL, such as "http://127.0.0.1:11434".

    Returns:
        True for an http or https URL whose host is "localhost" or a
        loopback IP address; False for any other host, or for text
        that is not such a URL.
    """
    try:
        parts = urllib.parse.urlsplit(endpoint)
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme not in SCHEMES or not host:
        return False
    if host == LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def ollama(provider: str, name: str) -> bool:
    """Reports whether a model is an Ollama model reached by litellm.

    Args:
        provider: The provider.
        name: The model string.

    Returns:
        True for a "litellm" model named "ollama/..." or
        "ollama_chat/...".
    """
    return provider == "litellm" and name.startswith(LOCAL)


def local(provider: str, name: str, endpoint: str | None = None) -> bool:
    """Reports whether a model is served on this machine.

    This is the one exception egress "deny" makes for a provider
    outside Vertex: an Ollama model reached through litellm, at a
    loopback endpoint or at none, which means Ollama's default on
    localhost.

    Args:
        provider: The provider.
        name: The model string.
        endpoint: The URL the model is served at, if one is set.

    Returns:
        True for a "litellm" model named "ollama/..." or
        "ollama_chat/..." whose endpoint is unset or loopback.
    """
    return ollama(provider, name) and (endpoint is None or loopback(endpoint))


class Model:
    """A language model reached through Google ADK.

    Attributes:
        name: The model string, such as "gemini-x".
        provider: The provider that serves it.
        temperature: The sampling temperature of every call.
        serving: Where a litellm model is served and whether an
            Ollama model thinks first.
        runner: Executes one turn and returns its reply.
        runs: One record per call, oldest first.
    """

    def __init__(
        self,
        name: str,
        provider: str = "gemini",
        egress: str = "deny",
        temperature: float = 0.0,
        runner: Runner | None = None,
        serving: Serving = Serving(),
    ) -> None:
        """Chooses the model, refusing what egress forbids.

        Args:
            name: The model string.
            provider: "gemini", "claude", "anthropic" or "litellm".
            egress: "deny" keeps prompts on Vertex or this machine;
                "allow" permits other providers.
            temperature: The sampling temperature.
            runner: Executes one turn; Adk when not given.
            serving: Where a litellm model is served, and whether
                an Ollama model thinks first.

        Raises:
            groundwork.core.errors.Invalid: The name is empty, the
                provider or egress is unknown, a claude model is not
                a bare claude-* string, egress is "deny" and the
                provider is neither on Vertex nor local, or thinking
                or window is set for a model that is not an Ollama
                model.
        """
        if not name:
            raise errors.Invalid("a model needs a name")
        if provider not in PROVIDERS:
            raise errors.Invalid(f"unknown provider {provider!r}")
        if egress not in EGRESS:
            raise errors.Invalid(f"egress must be deny or allow: {egress!r}")
        if (
            egress == "deny"
            and provider not in VERTEX
            and not local(provider, name, serving.endpoint)
        ):
            raise errors.Invalid(
                f"provider {provider} is neither on Vertex nor local;"
                " egress is deny"
            )
        if provider == "claude" and not name.startswith("claude-"):
            raise errors.Invalid(f"{name!r} is not a bare claude-* string")
        if serving.tuned() and not ollama(provider, name):
            raise errors.Invalid(
                "thinking and window are set only for an Ollama model,"
                f" not {name!r}"
            )
        self.name = name
        self.provider = provider
        self.temperature = temperature
        self.serving = serving
        self.runner: Runner = runner if runner is not None else Adk()
        self.runs: list[Run] = []

    def request(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> Request:
        """Writes down the turn one prompt asks of this model.

        Args:
            prompt: The full prompt.
            schema: A JSON schema the response must match, if any.

        Returns:
            The request, carrying this model's provider, name,
            temperature and serving settings.
        """
        return Request(
            provider=self.provider,
            model=self.name,
            prompt=prompt,
            schema=schema,
            temperature=self.temperature,
            endpoint=self.serving.endpoint,
            thinking=self.serving.thinking,
            window=self.serving.window,
            reply=self.serving.reply,
            deadline=self.serving.deadline,
        )

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Writes a response to a prompt in one agent turn.

        Records the call in runs, noting whether the temperature was
        honoured.

        Args:
            prompt: The full prompt.
            schema: A JSON schema the response must match, if any.

        Returns:
            The response text; with a schema, a JSON object.

        Raises:
            groundwork.core.errors.Invalid: A schema was given and the
                reply is not a JSON object holding its required keys.
            groundwork.core.errors.Error: The model failed or ran past
                its deadline.
        """
        reply = self.runner(self.request(prompt, schema))
        self.runs.append(
            Run(
                provider=self.provider,
                model=self.name,
                temperature=self.temperature,
                honoured=honoured(self.temperature, reply.temperature),
            )
        )
        if schema is None:
            return reply.text
        return conform(reply.text, schema)


def honoured(asked: float, carried: float | None) -> bool:
    """Rules whether a model request carried the temperature asked.

    Args:
        asked: The temperature asked for.
        carried: The temperature the request carried, if known.

    Returns:
        True when both are known and equal.
    """
    return carried is not None and math.isclose(asked, carried)


def conform(text: str, schema: Mapping[str, object]) -> str:
    """Checks that a reply is a JSON object holding required keys.

    A Markdown code fence around the JSON is removed first.

    Args:
        text: The reply text.
        schema: The JSON schema the reply should match.

    Returns:
        The object, written as compact JSON.

    Raises:
        groundwork.core.errors.Invalid: The text is not a JSON object,
            or a required key is missing.
    """
    stripped = text.strip()
    match = FENCE.match(stripped)
    if match is not None:
        stripped = match.group(1)
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as failure:
        raise errors.Invalid(f"the reply is not JSON: {failure}") from failure
    if not isinstance(parsed, dict):
        raise errors.Invalid("the reply is not a JSON object")
    required = schema.get("required", [])
    if isinstance(required, list):
        missing = [key for key in required if key not in parsed]
        if missing:
            raise errors.Invalid(f"the reply lacks {missing}")
    return json.dumps(parsed, ensure_ascii=False)


def annotation(spec: object, title: str) -> Any:
    """Turns one JSON schema node into a Python type annotation.

    Args:
        spec: The schema node.
        title: The name a nested object's model takes.

    Returns:
        The annotation: a scalar type, a list, a nested model, or Any
        when the node names no known type.
    """
    if not isinstance(spec, Mapping):
        return Any
    kind = spec.get("type")
    for name, scalar in SCALARS:
        if kind == name:
            return scalar
    if kind == "array":
        return list[annotation(spec.get("items"), title)]  # type: ignore[misc]
    if kind == "object" and isinstance(spec.get("properties"), Mapping):
        return shape(spec, title)
    if kind == "object":
        return dict[str, Any]
    return Any


def shape(
    schema: Mapping[str, object], title: str = "Answer"
) -> type[pydantic.BaseModel]:
    """Builds the pydantic model ADK takes as an output schema.

    Args:
        schema: A JSON schema for an object.
        title: The model's name.

    Returns:
        A model with one field per property; properties that are not
        required may be null.
    """
    properties = schema.get("properties")
    required = schema.get("required")
    needed = set(required) if isinstance(required, list) else set()
    fields: dict[str, Any] = {}
    if isinstance(properties, Mapping):
        for key, spec in properties.items():
            kind = annotation(spec, str(key).capitalize())
            if key in needed:
                fields[key] = (kind, ...)
            else:
                fields[key] = (kind | None, None)
    return pydantic.create_model(title, **fields)


def texts(event: Any) -> list[str]:
    """Reads the answer text of an ADK event, skipping thoughts.

    Args:
        event: An ADK event.

    Returns:
        The text of each answer part, in order.
    """
    content = getattr(event, "content", None)
    parts = getattr(content, "parts", None) or []
    return [
        part.text
        for part in parts
        if getattr(part, "text", None) and not getattr(part, "thought", False)
    ]


class Adk:
    """The runner that executes one turn of an ADK LlmAgent.

    Each call builds a fresh agent, runner and in-memory session, so
    no state is shared between calls.

    Attributes:
        loader: Imports a module by its dotted name; tests pass a
            fake that returns stand-in modules.
    """

    def __init__(
        self, loader: Callable[[str], Any] = importlib.import_module
    ) -> None:
        """Creates the runner.

        Args:
            loader: Imports a module by its dotted name.
        """
        self.loader = loader

    def __call__(self, request: Request) -> Reply:
        """Executes one turn and waits for its final response.

        Args:
            request: The turn to execute.

        Returns:
            The final response text and the temperature the model
            request carried.

        Raises:
            groundwork.core.errors.Invalid: The provider's package is
                missing.
            groundwork.core.errors.Error: The turn ran past the
                request's deadline, or the provider's client or its
                transport failed.
            Exception: Any other exception, a bug, raised as it is.
        """
        turn = asyncio.wait_for(self.turn(request), request.deadline)
        try:
            return asyncio.run(turn)
        except TimeoutError as error:
            limit = request.deadline
            within = "in time" if limit is None else f"within {limit:g}s"
            raise errors.Error(f"the model gave no reply {within}") from error
        except errors.Error:
            raise
        except Exception as error:
            if not external(error):
                raise
            raise fault(error) from error

    def resolve(self, request: Request) -> Any:
        """Chooses the model value an LlmAgent takes.

        Args:
            request: The turn to execute.

        ADK serves every claude-* model, on Vertex or not, from its
        anthropic_llm module, which imports the anthropic package; its
        lite_llm module needs litellm. Neither package comes with
        google-adk, so each is imported here, before the turn starts.

        A local model is pinned to its endpoint, or to Ollama's
        default on localhost, and litellm is told to read its price
        list from the package instead of fetching it, so nothing the
        turn does leaves the machine. That setting goes into the
        process environment before litellm is imported. A thinking
        switch is passed on as Ollama's "think", a window as its
        "num_ctx", and a deadline as litellm's own timeout.

        Returns:
            The model string for Vertex providers, or an AnthropicLlm
            or LiteLlm instance for the others.

        Raises:
            groundwork.core.errors.Invalid: The package the provider
                needs is not installed.
        """
        if request.provider == "gemini":
            return request.model
        if request.provider in ("claude", "anthropic"):
            module = self.require(
                "google.adk.models.anthropic_llm", "anthropic"
            )
            if request.provider == "claude":
                return request.model
            return module.AnthropicLlm(model=request.model)
        options: dict[str, Any] = {}
        if request.endpoint is not None:
            options["api_base"] = request.endpoint
        if local(request.provider, request.model, request.endpoint):
            options["api_base"] = request.endpoint or OLLAMA
            os.environ.setdefault(COSTS, "True")
        if request.thinking is not None:
            options["think"] = request.thinking
        if request.window is not None:
            options["num_ctx"] = request.window
        if request.deadline is not None:
            options["timeout"] = request.deadline
        module = self.require("google.adk.models.lite_llm", "litellm")
        return module.LiteLlm(model=request.model, **options)

    def require(self, module: str, package: str) -> Any:
        """Imports an ADK model module that needs an extra package.

        Args:
            module: The module's dotted name.
            package: The package it imports, which google-adk does
                not install.

        Returns:
            The module.

        Raises:
            groundwork.core.errors.Invalid: The module cannot be
                imported, so the package is missing.
        """
        try:
            return self.loader(module)
        except ImportError as error:
            raise errors.Invalid(
                f"this provider needs the {package} package, which the"
                f" agents extra does not install: {error}"
            ) from error

    async def turn(self, request: Request) -> Reply:
        """Runs the agent for one user message.

        Args:
            request: The turn to execute.

        The temperature is always asked for, and a reply cap as the
        maximum output tokens, which ADK hands litellm as its maximum
        completion tokens.

        Returns:
            The joined text of the final response and the temperature
            the last model request carried.
        """
        agents = self.loader("google.adk.agents")
        runners = self.loader("google.adk.runners")
        types = self.loader("google.genai.types")
        seen: list[float | None] = []

        def observe(*given: Any, **named: Any) -> None:
            """Records the temperature each model request carries.

            ADK passes the callback context and the model request,
            by keyword in current releases.

            Args:
                *given: The positional arguments ADK passes.
                **named: The keyword arguments ADK passes.
            """
            outgoing = named.get("llm_request", given[-1] if given else None)
            config = getattr(outgoing, "config", None)
            seen.append(getattr(config, "temperature", None))

        options: dict[str, Any] = {}
        if request.schema is not None:
            options["output_schema"] = shape(request.schema)
        generation: dict[str, Any] = {"temperature": request.temperature}
        if request.reply is not None:
            generation["max_output_tokens"] = request.reply
        agent = agents.LlmAgent(
            name=AGENT,
            model=self.resolve(request),
            instruction=INSTRUCTION,
            generate_content_config=types.GenerateContentConfig(**generation),
            before_model_callback=observe,
            **options,
        )
        runner = runners.InMemoryRunner(agent=agent, app_name=APP)
        session = await runner.session_service.create_session(
            app_name=APP, user_id=USER
        )
        message = types.Content(
            role="user", parts=[types.Part(text=request.prompt)]
        )
        found: list[str] = []
        async for event in runner.run_async(
            user_id=USER, session_id=session.id, new_message=message
        ):
            if event.is_final_response():
                found.extend(texts(event))
        return Reply("".join(found), seen[-1] if seen else None)
