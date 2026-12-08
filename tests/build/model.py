# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the ADK-backed writer, on a fake runner and fake ADK."""

import asyncio
import json
import os
import types
from collections.abc import AsyncIterator
from typing import Any

import pydantic
import pytest

from groundwork.build import model
from groundwork.core import errors
from tests.conformance import writers


def runner(request: model.Request) -> model.Reply:
    """Answers like a model: JSON when a schema is given.

    Args:
        request: The turn.

    Returns:
        A word, or a JSON object holding one, at the asked temperature.
    """
    if request.schema is None:
        return model.Reply("word", request.temperature)
    return model.Reply('```json\n{"word": "word"}\n```', request.temperature)


def test_conformance() -> None:
    """The model honours the Writer contract on a fake runner."""
    writers.verify(model.Model("gemini-x", runner=runner))


def test_egress() -> None:
    """Egress deny refuses providers that leave Vertex."""
    for provider in ("anthropic", "litellm"):
        with pytest.raises(errors.Invalid, match="egress is deny"):
            model.Model("some-model", provider=provider, runner=runner)
        with pytest.raises(errors.Invalid, match="egress is deny"):
            model.Model(
                "ollama/local",
                provider=provider,
                serving=model.Serving("http://example.com"),
                runner=runner,
            )
        allowed = model.Model(
            "some-model", provider=provider, egress="allow", runner=runner
        )
        assert allowed.write("Hi.") == "word"
    assert model.Model("claude-x-4", provider="claude", runner=runner).name


def test_local() -> None:
    """Egress deny accepts an Ollama model served on this machine."""
    for name, endpoint in (
        ("ollama/local", None),
        ("ollama_chat/local", "http://localhost:11434"),
        ("ollama_chat/local", "http://127.0.0.1:11434"),
        ("ollama_chat/local", "https://127.8.0.1"),
        ("ollama_chat/local", "http://[::1]:11434"),
    ):
        assert model.local("litellm", name, endpoint)
        local = model.Model(
            name, "litellm", runner=runner, serving=model.Serving(endpoint)
        )
        assert local.write("Hi.") == "word"


def test_remote() -> None:
    """Egress deny refuses anything that could leave the machine."""
    for provider, name, endpoint in (
        ("litellm", "ollama_chat/local", "http://example.com:11434"),
        ("litellm", "ollama_chat/local", "http://10.0.0.5:11434"),
        ("litellm", "ollama_chat/local", "http://127.0.0.1.example.com"),
        ("litellm", "ollama_chat/local", "ftp://localhost"),
        ("litellm", "ollama_chat/local", "localhost:11434"),
        ("litellm", "ollama_chat/local", "http://[::1"),
        ("litellm", "ollama_chat/local", "http://"),
        ("litellm", "openai/gpt", None),
        ("litellm", "openai/gpt", "http://localhost:4000"),
        ("anthropic", "ollama/local", None),
    ):
        assert not model.local(provider, name, endpoint)
        with pytest.raises(errors.Invalid, match="nor local"):
            model.Model(
                name, provider, runner=runner, serving=model.Serving(endpoint)
            )


def test_invalid() -> None:
    """Unknown providers, egress values and bad names are refused."""
    with pytest.raises(errors.Invalid, match="unknown provider"):
        model.Model("x", provider="openai", runner=runner)
    with pytest.raises(errors.Invalid, match="egress"):
        model.Model("x", egress="open", runner=runner)
    with pytest.raises(errors.Invalid, match="bare claude"):
        model.Model("opus", provider="claude", runner=runner)
    with pytest.raises(errors.Invalid, match="name"):
        model.Model("", runner=runner)


def test_honoured() -> None:
    """Each call records whether the temperature reached the model."""
    writer = model.Model("gemini-x", runner=runner)
    writer.write("Hi.")
    deaf = model.Model(
        "gemini-x", runner=lambda request: model.Reply("x", None)
    )
    deaf.write("Hi.")
    louder = model.Model(
        "gemini-x", runner=lambda request: model.Reply("x", 1.0)
    )
    louder.write("Hi.")
    assert [run.honoured for run in writer.runs] == [True]
    assert [run.honoured for run in deaf.runs + louder.runs] == [False, False]
    assert writer.runs[0] == model.Run("gemini", "gemini-x", 0.0, True)


def test_conform() -> None:
    """Replies to a schema must be JSON objects with required keys."""
    schema = {"type": "object", "required": ["word"]}
    assert model.conform(' {"word": 1} ', schema) == '{"word": 1}'
    with pytest.raises(errors.Invalid, match="not JSON"):
        model.conform("word", schema)
    with pytest.raises(errors.Invalid, match="not a JSON object"):
        model.conform("[1]", schema)
    with pytest.raises(errors.Invalid, match="lacks"):
        model.conform("{}", schema)
    assert model.conform("{}", {"required": "word"}) == "{}"


def test_shape() -> None:
    """JSON schemas become the pydantic models ADK accepts."""
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "count": {"type": "integer"},
            "share": {"type": "number"},
            "flag": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "lines": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
            },
            "extra": {"type": "object"},
            "loose": {},
            "odd": "text",
        },
        "required": ["name", "lines"],
    }
    answer = model.shape(schema)
    parsed = answer.model_validate(
        {"name": "a", "count": 2, "lines": [{"name": "b"}], "extra": {}}
    )
    assert parsed.model_dump()["lines"] == [{"name": "b"}]
    assert parsed.model_dump()["share"] is None
    with pytest.raises(pydantic.ValidationError):
        answer.model_validate({"name": "a"})
    assert not model.shape({}).model_fields


class Agent:
    """A stand-in for google.adk.agents.LlmAgent.

    Attributes:
        options: The keyword arguments it was built with.
    """

    def __init__(self, **options: Any) -> None:
        """Keeps the options.

        Args:
            **options: The agent's settings.
        """
        self.options = options


class Service:
    """A stand-in for ADK's in-memory session service.

    Attributes:
        made: The keyword arguments of each session created.
    """

    def __init__(self) -> None:
        """Creates the service."""
        self.made: list[dict[str, Any]] = []

    async def create_session(  # pylint: disable=invalid-name
        self, **options: Any
    ) -> Any:
        """Creates a session.

        Args:
            **options: The app and user.

        Returns:
            A session with an id.
        """
        self.made.append(options)
        return types.SimpleNamespace(id="session")


class Runner:
    """A stand-in for google.adk.runners.InMemoryRunner.

    Attributes:
        agent: The agent it runs.
        options: The keyword arguments it was built with.
        session_service: The session service, as ADK names it.
    """

    def __init__(self, **options: Any) -> None:
        """Keeps the agent and options.

        Args:
            **options: The agent and app name.
        """
        self.agent = options["agent"]
        self.options = options
        self.session_service = Service()  # pylint: disable=invalid-name

    async def run_async(  # pylint: disable=invalid-name
        self, **options: Any
    ) -> AsyncIterator[Any]:
        """Calls the model callback, then yields events.

        Args:
            **options: The user, session and message.

        Yields:
            A partial event, then a final one with a thought part.
        """
        settings = self.agent.options
        settings["before_model_callback"](
            callback_context=None,
            llm_request=types.SimpleNamespace(
                config=settings["generate_content_config"]
            ),
        )
        text = options["new_message"].parts[0].text
        if "output_schema" in settings:
            text = json.dumps({"word": text})
        yield event(False, [])
        yield event(
            True,
            [
                types.SimpleNamespace(text="thinking", thought=True),
                types.SimpleNamespace(text=text, thought=False),
            ],
        )


def event(final: bool, parts: list[Any]) -> Any:
    """Builds a stand-in ADK event.

    Args:
        final: Whether it is the final response.
        parts: The content parts.

    Returns:
        The event.
    """
    return types.SimpleNamespace(
        is_final_response=lambda: final,
        content=types.SimpleNamespace(parts=parts),
    )


def namespace(**members: Any) -> Any:
    """Builds a stand-in module or value.

    Args:
        **members: Its attributes.

    Returns:
        The namespace.
    """
    return types.SimpleNamespace(**members)


def lite(**options: Any) -> Any:
    """Stands in for ADK's LiteLlm.

    Args:
        **options: The model and any litellm settings.

    Returns:
        "litellm" and the model; with settings, those as well.
    """
    name = options.pop("model")
    if options:
        return ("litellm", name, options)
    return ("litellm", name)


def modules(
    built: list[Runner] | None = None, kind: type[Runner] = Runner
) -> dict[str, Any]:
    """Builds stand-ins for the ADK and genai modules a turn imports.

    Args:
        built: Collects every runner built, when given.
        kind: The runner class to build.

    Returns:
        Each module by dotted name.
    """

    def make(**options: Any) -> Runner:
        """Builds a runner and records it.

        Args:
            **options: The agent and app name.

        Returns:
            The runner.
        """
        made = kind(**options)
        if built is not None:
            built.append(made)
        return made

    return {
        "google.adk.agents": namespace(LlmAgent=Agent),
        "google.adk.runners": namespace(InMemoryRunner=make),
        "google.genai.types": namespace(
            GenerateContentConfig=namespace,
            Content=namespace,
            Part=namespace,
        ),
        "google.adk.models.anthropic_llm": namespace(
            AnthropicLlm=lambda **options: ("anthropic", options["model"])
        ),
        "google.adk.models.lite_llm": namespace(LiteLlm=lite),
    }


def test_adk() -> None:
    """A turn runs one LlmAgent at the asked temperature."""
    built: list[Runner] = []
    writer = model.Model(
        "gemini-x", runner=model.Adk(modules(built).__getitem__)
    )
    assert writer.write("Say hi.") == "Say hi."
    assert json.loads(writer.write("Hi.", {"required": ["word"]})) == {
        "word": "Hi."
    }
    assert len(built) == 2
    plain, shaped = built[0], built[1]
    settings = plain.agent.options
    assert settings["model"] == "gemini-x"
    assert settings["generate_content_config"].temperature == 0.0
    assert "output_schema" not in settings
    assert issubclass(
        shaped.agent.options["output_schema"], pydantic.BaseModel
    )
    assert plain.session_service.made == [
        {"app_name": model.APP, "user_id": model.USER}
    ]
    assert [run.honoured for run in writer.runs] == [True, True]


def test_providers() -> None:
    """Providers outside Vertex use ADK's own model classes."""
    adk = model.Adk(modules().__getitem__)

    def request(provider: str) -> model.Request:
        """Builds a request for a provider.

        Args:
            provider: The provider.

        Returns:
            The request.
        """
        return model.Request(provider, "some-model", "Hi.", None, 0.0)

    assert adk.resolve(request("gemini")) == "some-model"
    assert adk.resolve(request("claude")) == "some-model"
    assert adk.resolve(request("anthropic")) == ("anthropic", "some-model")
    assert adk.resolve(request("litellm")) == ("litellm", "some-model")


def test_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """A local model is pinned to its endpoint and fetches nothing.

    Args:
        monkeypatch: Clears the price list setting first.
    """
    monkeypatch.delenv(model.COSTS, raising=False)
    adk = model.Adk(modules().__getitem__)
    plain = model.Request("litellm", "ollama/local", "Hi.", None, 0.0)
    assert adk.resolve(plain) == (
        "litellm",
        "ollama/local",
        {"api_base": model.OLLAMA},
    )
    assert os.environ[model.COSTS] == "True"
    chosen = model.Request(
        "litellm", "ollama/local", "Hi.", None, 0.0, "http://[::1]:9"
    )
    assert adk.resolve(chosen)[2] == {"api_base": "http://[::1]:9"}
    remote = model.Request(
        "litellm", "openai/gpt", "Hi.", None, 0.0, "http://proxy:4000"
    )
    assert adk.resolve(remote)[2] == {"api_base": "http://proxy:4000"}


def test_thinking() -> None:
    """Only an Ollama model takes a thinking switch, sent as think."""
    seen: list[model.Request] = []

    def record(request: model.Request) -> model.Reply:
        """Records the request and answers.

        Args:
            request: The turn.

        Returns:
            A word.
        """
        seen.append(request)
        return model.Reply("word", request.temperature)

    writer = model.Model(
        "ollama/local",
        "litellm",
        runner=record,
        serving=model.Serving(thinking=False),
    )
    writer.write("Hi.")
    assert seen[0].thinking is False
    adk = model.Adk(modules().__getitem__)
    assert adk.resolve(seen[0])[2] == {
        "api_base": model.OLLAMA,
        "think": False,
    }
    wide = model.Model(
        "ollama/local",
        "litellm",
        runner=record,
        serving=model.Serving(window=16384),
    )
    wide.write("Hi.")
    assert adk.resolve(seen[-1])[2]["num_ctx"] == 16384
    with pytest.raises(errors.Invalid, match="window"):
        model.Model("gemini-x", runner=runner, serving=model.Serving(window=8))
    with pytest.raises(errors.Invalid, match="thinking"):
        model.Model(
            "gemini-x", runner=runner, serving=model.Serving(thinking=False)
        )
    with pytest.raises(errors.Invalid, match="thinking"):
        model.Model(
            "openai/gpt",
            "litellm",
            "allow",
            runner=runner,
            serving=model.Serving(thinking=True),
        )


def test_packages() -> None:
    """A provider whose package is missing is refused before a turn."""
    found = modules()

    def bare(name: str) -> Any:
        """Imports like a google-adk without anthropic or litellm.

        Args:
            name: The module's dotted name.

        Returns:
            The stand-in module.

        Raises:
            ImportError: The module needs a missing package.
        """
        if name.startswith("google.adk.models."):
            raise ImportError(f"{name} needs a missing package")
        return found[name]

    adk = model.Adk(bare)
    assert adk.resolve(model.Request("gemini", "g", "Hi.", None, 0.0)) == "g"
    for provider, package in (
        ("claude", "anthropic"),
        ("anthropic", "anthropic"),
        ("litellm", "litellm"),
    ):
        request = model.Request(provider, "some-model", "Hi.", None, 0.0)
        with pytest.raises(errors.Invalid, match=package):
            adk.resolve(request)


def test_unknown() -> None:
    """A callback without a request config records no temperature."""

    class Silent(Runner):
        """A runner whose model request carries no config."""

        async def run_async(  # pylint: disable=invalid-name
            self, **options: Any
        ) -> AsyncIterator[Any]:
            """Calls the callback positionally, without a config.

            Args:
                **options: The user, session and message.

            Yields:
                One final event with no content.
            """
            del options
            self.agent.options["before_model_callback"](None, None)
            yield types.SimpleNamespace(
                is_final_response=lambda: True, content=None
            )

    stand = modules(kind=Silent)
    writer = model.Model("gemini-x", runner=model.Adk(stand.__getitem__))
    assert writer.write("Hi.") == ""
    assert not writer.runs[0].honoured


def test_default() -> None:
    """Without a runner, the model runs on ADK, imported lazily."""
    assert isinstance(model.Model("gemini-x").runner, model.Adk)
    assert model.texts(types.SimpleNamespace()) == []


class Stalled(Runner):
    """A runner whose model never answers."""

    async def run_async(  # pylint: disable=invalid-name
        self, **options: Any
    ) -> AsyncIterator[Any]:
        """Waits far longer than any deadline a test sets.

        Args:
            **options: The user, session and message.

        Yields:
            Nothing; it is cancelled first.
        """
        del options
        await asyncio.sleep(60)
        yield event(True, [])


class Broken(Runner):
    """A runner whose provider fails with an error of its own."""

    async def run_async(  # pylint: disable=invalid-name
        self, **options: Any
    ) -> AsyncIterator[Any]:
        """Fails the way a provider's client does.

        Args:
            **options: The user, session and message.

        Yields:
            Nothing; it raises first.

        Raises:
            ConnectionError: Always, like a refused connection.
        """
        del options
        if self.agent is not None:
            raise ConnectionError("connection refused")
        yield event(True, [])


def test_capped() -> None:
    """A reply cap and a deadline reach the request and litellm."""
    built: list[Runner] = []
    serving = model.Serving(reply=2048, deadline=90.0)
    writer = model.Model(
        "ollama_chat/local",
        "litellm",
        runner=model.Adk(modules(built).__getitem__),
        serving=serving,
    )
    assert writer.write("Hi.") == "Hi."
    request = writer.request("Hi.")
    assert (request.reply, request.deadline) == (2048, 90.0)
    settings = built[0].agent.options
    assert settings["generate_content_config"].max_output_tokens == 2048
    assert settings["model"][2]["timeout"] == 90.0
    plain = model.Model(
        "gemini-x", runner=model.Adk(modules(built).__getitem__)
    )
    plain.write("Hi.")
    config = built[-1].agent.options["generate_content_config"]
    assert not hasattr(config, "max_output_tokens")


def test_deadline() -> None:
    """A turn past its deadline fails as a groundwork error."""
    stalled = model.Model(
        "gemini-x",
        runner=model.Adk(modules(kind=Stalled).__getitem__),
        serving=model.Serving(deadline=0.01),
    )
    with pytest.raises(errors.Error, match="within 0.01s"):
        stalled.write("Hi.")
    adk = model.Adk(modules(kind=Stalled).__getitem__)
    request = model.Request("gemini", "g", "Hi.", None, 0.0)

    async def late(request: model.Request) -> model.Reply:
        """Times out the way a provider's client does.

        Args:
            request: The turn.

        Raises:
            TimeoutError: Always.
        """
        del request
        raise TimeoutError("read timed out")

    adk.turn = late  # type: ignore[method-assign]
    with pytest.raises(errors.Error, match="in time"):
        adk(request)


class Buggy(Runner):
    """A runner with a bug of its own, not the provider's."""

    async def run_async(  # pylint: disable=invalid-name
        self, **options: Any
    ) -> AsyncIterator[Any]:
        """Fails the way code with a bug does.

        Args:
            **options: The user, session and message.

        Yields:
            Nothing; it raises first.

        Raises:
            AttributeError: Always.
        """
        del options
        if self.agent is not None:
            raise AttributeError("no attribute 'parts'")
        yield event(True, [])


def test_external() -> None:
    """Only a provider's or a transport's exception is the model's."""
    outside = type("APIError", (Exception,), {"__module__": "httpx._types"})
    assert model.external(outside("down"))
    assert model.external(TimeoutError("late"))
    assert not model.external(KeyError("parts"))
    assert str(model.fault(outside("down"))) == (
        "the model failed: APIError: down"
    )


def test_failed() -> None:
    """A provider's own exception becomes a groundwork error."""
    broken = model.Model(
        "gemini-x", runner=model.Adk(modules(kind=Broken).__getitem__)
    )
    with pytest.raises(errors.Error, match="ConnectionError: connection"):
        broken.write("Hi.")
    buggy = model.Model(
        "gemini-x", runner=model.Adk(modules(kind=Buggy).__getitem__)
    )
    with pytest.raises(AttributeError, match="parts"):
        buggy.write("Hi.")
    found = modules()

    def bare(name: str) -> Any:
        """Imports like a google-adk without litellm.

        Args:
            name: The module's dotted name.

        Returns:
            The stand-in module.

        Raises:
            ImportError: The module needs litellm.
        """
        if name.endswith("lite_llm"):
            raise ImportError(name)
        return found[name]

    request = model.Request("litellm", "ollama/local", "Hi.", None, 0.0)
    with pytest.raises(errors.Invalid, match="litellm"):
        model.Adk(bare)(request)
