# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the wiring builds each implementation from the settings."""

import dataclasses
import datetime
import importlib
import json
import pathlib
import sqlite3
import subprocess
import tempfile
import types
from typing import Any

import pydantic
import pytest
import starlette.applications

from groundwork.build import builder
from groundwork.bundle import bundle
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.credentials import group
from groundwork.credentials import service
from groundwork.credentials import user
from groundwork.credentials import vault as vaults
from groundwork.documents import pipeline
from groundwork.documents import reader as readers
from groundwork.documents.extractors import gemini
from groundwork.evaluation import harness
from groundwork.evaluation import plan as plans
from groundwork.evaluation import suites
from groundwork.evaluation.mutations import scale
from groundwork.evaluation.arms import adk
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import full
from groundwork.evaluation.arms import managed
from groundwork.evaluation.arms import stripped
from groundwork.evaluation.runners import cloud
from groundwork.evaluation.runners import local
from groundwork.evolve import classify
from groundwork.packs import redaction
from groundwork.release import gate
from groundwork.server import budget
from groundwork.server import directory
from groundwork.server import identity as callers
from groundwork.server import oauth
from groundwork.server import parameters
from groundwork.settings import config
from groundwork.sources import bigquery
from groundwork.sources import logs
from groundwork.sources import sqlite
from groundwork.sources import storage
from groundwork.sources import xbrl
from groundwork.watch import publish
from groundwork.watch import watcher
from tests.build import fakes as building
from tests.cli import fakes
from tests.documents import fakes as documents
from tests.server import fakes as serving

KEY = "projects/p/locations/l/keyRings/r/cryptoKeys/k"


def settle(**blocks: Any) -> config.Config:
    """Builds a configuration from top-level blocks.

    Args:
        **blocks: The blocks besides the version.

    Returns:
        The validated configuration.
    """
    return config.Config.model_validate({"version": "0.5", **blocks})


def delegation() -> config.Config:
    """Builds a user-mode configuration with every reference set.

    Returns:
        The configuration.
    """
    return settle(
        access={"mode": "user"},
        server={
            "url": "https://mcp.acme.com/",
            "secret": "SIGNING",
            "google": {"client": "CLIENT", "secret": "PASSWORD"},
            "vault": {"key": KEY},
        },
    )


def remember(asked: list[Any], made: object) -> Any:
    """Makes a factory that records its arguments.

    Args:
        asked: Where each call's arguments are recorded.
        made: What every call returns.

    Returns:
        The factory.
    """

    def build(*arguments: Any) -> object:
        """Records the arguments.

        Args:
            *arguments: The factory's arguments.

        Returns:
            The made object.
        """
        asked.append(arguments)
        return made

    return build


def keeper() -> Any:
    """Builds a vault over memory.

    Returns:
        The vault.
    """
    return serving.vault()


def test_reveal() -> None:
    """Secrets come from the environment or Secret Manager only."""
    environ = {"NAME": "value"}
    assert wiring.reveal("NAME", "k", environ) == "value"
    found = wiring.reveal("projects/p/secrets/s", "k", {}, lambda name: name)
    assert found == "projects/p/secrets/s"
    with pytest.raises(errors.Invalid, match="k is not configured"):
        wiring.reveal(None, "k", environ)
    with pytest.raises(errors.Invalid, match="names MISSING"):
        wiring.reveal("MISSING", "k", environ)


def test_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Secret Manager is read at the latest version, if installed.

    Args:
        monkeypatch: Replaces the library loader.
    """
    asked: list[str] = []

    def access(request: dict[str, str]) -> Any:
        """Answers one access request.

        Args:
            request: The request.

        Returns:
            A response holding the secret.
        """
        asked.append(request["name"])
        payload = types.SimpleNamespace(data=b"shh")
        return types.SimpleNamespace(payload=payload)

    client = types.SimpleNamespace(access_secret_version=access)
    library = types.SimpleNamespace(SecretManagerServiceClient=lambda: client)
    monkeypatch.setattr(importlib, "import_module", lambda _: library)
    assert wiring.fetch("projects/p/secrets/s") == "shh"
    assert wiring.fetch("projects/p/secrets/s/versions/2") == "shh"
    assert asked == [
        "projects/p/secrets/s/versions/latest",
        "projects/p/secrets/s/versions/2",
    ]

    def missing(name: str) -> Any:
        """Fails to import.

        Args:
            name: The module.

        Raises:
            ImportError: Always.
        """
        raise ImportError(name)

    monkeypatch.setattr(importlib, "import_module", missing)
    with pytest.raises(errors.Invalid, match="secret-manager"):
        wiring.fetch("projects/p/secrets/s")


def test_adc() -> None:
    """The running identity's credentials come from ADC, read-only."""
    seen: list[Any] = []

    def default(scopes: list[str]) -> tuple[str, str]:
        """Finds stand-in default credentials.

        Args:
            scopes: The scopes asked for.

        Returns:
            The credentials and project.
        """
        seen.extend(scopes)
        return "adc", "acme"

    assert wiring.adc(default) == "adc"
    assert all("read" in scope for scope in seen)


def test_plugins() -> None:
    """Every first-party source is registered as an entry point."""
    found = wiring.plugins()
    assert found["bigquery"] is bigquery.Bigquery
    assert found["logs"] is logs.Logs
    assert found["storage"] is storage.Storage
    assert found["sqlite"] is sqlite.Sqlite
    assert set(found) >= {"bigquery", "logs", "sqlite", "storage", "xbrl"}


def test_sources() -> None:
    """Each kind is built from its plugin with its own client."""
    with tempfile.TemporaryDirectory() as folder:
        database = pathlib.Path(folder) / "shop.sqlite"
        sqlite3.connect(database).close()
        found, asked = assemble(database)
    shop = found["shop"]
    assert isinstance(shop, sqlite.Sqlite)
    assert shop.path == database.resolve()
    tables = found["warehouse"]
    assert isinstance(tables, bigquery.Bigquery)
    assert tables.datasets == ("sales",) and tables.project == "acme"
    assert isinstance(found["requests"], logs.Logs)
    files = found["files"]
    assert isinstance(files, storage.Storage)
    assert files.prefixes == ("gs://acme/raw/", "gs://other/x/")
    assert asked == [("bigquery", "acme"), ("logs", "acme"), ("storage", "")]


def assemble(
    database: pathlib.Path,
) -> tuple[dict[str, seams.Source], list[tuple[str, str]]]:
    """Builds one source of each configurable kind.

    Args:
        database: The sqlite source's file.

    Returns:
        The sources, by name, and each client asked for.
    """
    settings = settle(
        sources=[
            {
                "name": "warehouse",
                "kind": "bigquery",
                "projects": ["acme"],
                "datasets": ["sales"],
            },
            {
                "name": "requests",
                "kind": "logs",
                "project": "acme",
                "logs": ["run"],
            },
            {
                "name": "files",
                "kind": "storage",
                "bucket": "gs://acme/",
                "prefixes": ["raw/", "gs://other/x/"],
            },
            {"name": "shop", "kind": "sqlite", "path": str(database)},
        ]
    )
    asked: list[tuple[str, str]] = []

    def connect(kind: str, project: str) -> str:
        """Builds a stand-in client.

        Args:
            kind: The source kind.
            project: The project.

        Returns:
            The client's name.
        """
        asked.append((kind, project))
        return f"client:{kind}"

    return wiring.sources(settings, connect=connect), asked


@pytest.mark.parametrize(
    "entry,message",
    [
        ({"kind": "bigquery", "projects": ["a", "b"]}, "one project"),
        ({"kind": "logs"}, "needs a project"),
        ({"kind": "storage", "prefixes": ["raw/"]}, "needs a bucket"),
        ({"kind": "sqlite"}, "needs a path"),
        ({"kind": "sqlite", "path": "/absent.sqlite"}, "not a database"),
        ({"kind": "xbrl"}, "needs entities"),
        ({"kind": "xbrl", "entities": ["1"]}, "needs entities"),
        ({"kind": "nosql"}, "no plugin"),
    ],
)
def test_unbuildable(entry: dict[str, Any], message: str) -> None:
    """A source that cannot be built from the file is refused.

    Args:
        entry: The source's keys besides its name.
        message: Part of the expected message.
    """
    settings = settle(sources=[{"name": "x", **entry}])
    with pytest.raises(errors.Invalid, match=message):
        wiring.sources(settings, connect=lambda kind, project: None)


FILER = {
    "name": "filings",
    "kind": "xbrl",
    "entities": ["0000320193"],
    "elements": {"pat": "us-gaap:ProfitLoss"},
    "agent": "AGENT",
}


def test_xbrl() -> None:
    """An xbrl source is built by Xbrl.build, its agent by reference."""
    settings = settle(sources=[FILER])
    contact = {"AGENT": "Acme Finance ops@acme.com"}
    found = wiring.sources(settings, connect=None, environ=contact)
    filed = found["filings"]
    assert isinstance(filed, xbrl.Xbrl)
    assert filed.entities == ("0000320193",)
    assert filed.elements == {"pat": "us-gaap:ProfitLoss"}
    remote = getattr(filed.fetch, "__self__", None)
    assert isinstance(remote, xbrl.Remote)
    assert remote.agent == "Acme Finance ops@acme.com"
    assert remote.url == wiring.FILINGS
    assert wiring.filings(found, "filings") == filed.facts
    other = settle(sources=[{**FILER, "url": "https://x.example/{entity}"}])
    moved = wiring.sources(other, environ=contact)["filings"]
    assert getattr(getattr(moved, "fetch"), "__self__").url.startswith(
        "https://x.example"
    )
    with pytest.raises(errors.Invalid, match="sources.filings.agent"):
        wiring.sources(settings, environ={})
    with pytest.raises(errors.Invalid, match="no build"):
        wiring.sources(settings, {"xbrl": logs.Logs}, environ=contact)
    with pytest.raises(errors.Invalid, match="no XBRL facts"):
        wiring.filings({"logs": serving.Logbook()}, "logs")


def test_impostor() -> None:
    """A plugin that builds no Source is refused."""
    settings = settle(sources=[{"name": "x", "kind": "logs", "project": "p"}])
    classes = {"logs": lambda *arguments: object()}
    with pytest.raises(errors.Invalid, match="builds no Source"):
        wiring.sources(settings, classes, lambda kind, project: None)


def test_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """By default sources reach the platform as the running identity.

    Args:
        monkeypatch: Replaces the client factories.
    """
    built: list[tuple[str, object]] = []

    def reach(kind: str, project: str, identity: object) -> object:
        """Records a client request.

        Args:
            kind: The source kind.
            project: The project.
            identity: The credentials.

        Returns:
            A stand-in client.
        """
        built.append((kind, identity))
        return f"{kind}:{project}"

    monkeypatch.setattr(wiring, "reach", reach)
    monkeypatch.setattr(wiring, "adc", lambda: "adc")
    entries = [
        {"name": "a", "kind": "logs", "project": "p"},
        {"name": "b", "kind": "logs", "project": "p"},
    ]
    wiring.sources(settle(sources=entries))
    assert built == [("logs", "adc"), ("logs", "adc")]
    built.clear()
    wiring.sources(settle(sources=entries[:1]), identity="me")
    assert built == [("logs", "me")]


def test_reach() -> None:
    """Only the first-party kinds have platform clients."""
    with pytest.raises(errors.Invalid, match="no client"):
        wiring.reach("xbrl", "", None)


def warehouse() -> bigquery.Bigquery:
    """Builds a BigQuery source over a fake client.

    Returns:
        The source.
    """
    platform = serving.Platform([])
    return bigquery.Bigquery(
        "warehouse", serving.Engine(None, platform), "acme", ["sales"]
    )


def test_executors() -> None:
    """Only BigQuery sources are wrapped to run metrics."""
    found = wiring.executors(
        {"warehouse": warehouse(), "logs": serving.Logbook()},
        serving.Jobs().submit,
    )
    assert isinstance(found["warehouse"], parameters.Executor)
    assert isinstance(found["logs"], serving.Logbook)


def test_credentials() -> None:
    """Each access mode issues its own kind of credentials."""
    assert isinstance(
        wiring.credentials(settle(access={"mode": "service"})), service.Service
    )
    mode = wiring.credentials(
        settle(access={"mode": "group", "groups": fakes.GROUPS})
    )
    assert isinstance(mode, group.Group) and mode.accounts == fakes.GROUPS
    delegated = wiring.credentials(delegation(), fakes.ENVIRON, keeper())
    assert isinstance(delegated, user.User)
    assert (delegated.client, delegated.secret) == ("client", "password")
    with pytest.raises(errors.Invalid, match="google.client"):
        wiring.credentials(settle(), {}, keeper())


def test_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """User mode's vault needs a key, and uses Firestore and KMS.

    Args:
        monkeypatch: Replaces the Firestore and KMS factories.
    """
    store, cipher = serving.Memory(), serving.Mirror()
    assert wiring.vault(delegation(), store, cipher).store is store
    with pytest.raises(errors.Invalid, match="vault.key"):
        wiring.vault(settle(), store)
    asked: list[Any] = []
    monkeypatch.setattr(vaults, "collection", remember(asked, store))
    monkeypatch.setattr(vaults, "key", remember(asked, cipher))
    found = wiring.vault(delegation())
    assert (found.store, found.cipher) == (store, cipher)
    assert asked == [(KEY,), ("tokens", None)]


def test_writer() -> None:
    """Each role writes with its model, within egress."""
    settings = settle(
        models={"builder": {"model": "a"}, "agent": {"model": "b"}}
    )
    assert wiring.writer(settings).name == "a"
    assert wiring.writer(settings, "agent").name == "b"


def test_speaker() -> None:
    """The agent arm speaks through the configured model's settings."""
    plain = wiring.speaker(settle(models={"agent": {"model": "b"}}))
    assert plain.model == "b" and plain.name == "b"
    assert plain.reply is None and plain.deadline is None
    served = {
        "provider": "litellm",
        "model": "ollama_chat/local",
        "reply": 256,
        "deadline": "45s",
    }

    def loader(name: str) -> Any:
        """Imports a stand-in for ADK's litellm module.

        Args:
            name: The module's dotted name.

        Returns:
            A module whose LiteLlm records its arguments.
        """
        del name
        return types.SimpleNamespace(LiteLlm=lambda **options: options)

    settings = settle(models={"agent": served, "temperature": 0.2})
    voice = wiring.speaker(settings, loader)
    assert voice.model["model"] == "ollama_chat/local"
    assert voice.model["timeout"] == 45.0
    assert (voice.reply, voice.deadline, voice.temperature) == (
        256,
        45.0,
        0.2,
    )
    assert voice.loader is loader


def test_agency() -> None:
    """The subject agent runs on the configured provider and model."""
    subject = wiring.agency(settle(models={"agent": {"model": "b"}}))
    assert isinstance(subject.converse, adk.Adk)
    assert subject.converse.model == "b"
    assert subject.converse.temperature == 0.0
    ollama = {
        "provider": "litellm",
        "model": "ollama_chat/local",
        "thinking": False,
        "window": 8192,
    }
    found: dict[str, Any] = {}

    def loader(name: str) -> Any:
        """Imports a stand-in for ADK's litellm module.

        Args:
            name: The module's dotted name.

        Returns:
            A module whose LiteLlm records its arguments.
        """
        found["module"] = name
        return types.SimpleNamespace(LiteLlm=lambda **options: options)

    settings = settle(models={"agent": ollama, "temperature": 0.2})
    subject = wiring.agency(settings, loader)
    assert isinstance(subject.converse, adk.Adk)
    assert subject.converse.model == {
        "model": "ollama_chat/local",
        "api_base": "http://localhost:11434",
        "think": False,
        "num_ctx": 8192,
    }
    assert subject.converse.temperature == 0.2
    patient = wiring.agency(settings, loader, timeout=900.0)
    assert isinstance(patient.converse, adk.Adk)
    assert patient.converse.timeout == 900.0
    assert found["module"] == "google.adk.models.lite_llm"


def test_roles() -> None:
    """Each agent role writes on its own model, behind redaction."""
    vertex = {"provider": "gemini", "model": "gemini-x"}
    claude = {"provider": "claude", "model": "claude-x"}
    settings = settle(
        models={
            "paraphraser": vertex,
            "synthesizer": vertex,
            "solvers": [vertex, claude],
            "triage": claude,
        },
        server={"limits": {"rows": 7}},
    )
    build = wiring.writers(settings, [])
    assert build(config.Model.model_validate(claude)).name == "claude-x"
    assert (
        wiring.compose(settings, config.Model.model_validate(vertex)).name
        == "gemini-x"
    )
    bounded = config.Model.model_validate(
        dict(vertex, reply=2048, deadline="2m")
    )
    served = wiring.compose(settings, bounded).serving
    assert (served.reply, served.deadline) == (2048, 120.0)
    assert wiring.compose(settings, config.Model()).serving.deadline is None
    built: list[str] = []

    def sources() -> dict[str, seams.Source]:
        """Records that the sources were built.

        Returns:
            No source.
        """
        built.append("sources")
        return {}

    team = wiring.crew(settings, build, sources, lambda: "worker")
    assert team.paraphraser is not None and team.synthesizer is not None
    assert [solver.name for solver in team.solvers] == [
        "gemini-x",
        "claude-x",
    ]
    assert (team.credentials, team.limits.rows) == ("worker", 7)
    assert built == ["sources"]
    found = wiring.triage(settings, build)
    assert found is not None and found.writer.name == "claude-x"
    bare = wiring.crew(settle(), build, dict, lambda: "unused")
    assert bare == wiring.Crew()
    assert wiring.triage(settle(), build) is None


def test_dual() -> None:
    """The retail universe's dataset must be bound by a source."""
    vertex = {"provider": "gemini", "model": "gemini-x"}
    claude = {"provider": "claude", "model": "claude-x"}
    entry = {
        "name": "shop",
        "kind": "bigquery",
        "projects": ["bigquery-public-data"],
        "datasets": ["thelook_ecommerce"],
    }
    families = fakes.ROOT / "questions" / "families.yaml"
    settings = settle(
        models={"synthesizer": vertex, "solvers": [vertex, claude]},
        sources=[entry],
    )
    shop = fakes.Source("shop")
    build = wiring.writers(settings, [])
    team = wiring.crew(settings, build, lambda: {"shop": shop}, lambda: 1)
    made = wiring.dual(settings, team, families)
    assert made is not None and made.source is shop
    assert made.dataset == "bigquery-public-data.thelook_ecommerce"
    assert wiring.dual(settings, wiring.Crew(), families) is None
    unbound = dataclasses.replace(team, sources={})
    with pytest.raises(errors.Invalid, match="no bigquery source"):
        wiring.dual(settings, unbound, families)
    with tempfile.TemporaryDirectory() as folder:
        file = pathlib.Path(folder) / "families.yaml"
        file.write_text("universes: {finance: f.yaml}\n", "utf-8")
        with pytest.raises(errors.Invalid, match="no retail universe"):
            wiring.dual(settings, team, file)
        with pytest.raises(errors.Invalid):
            wiring.universe(pathlib.Path(folder) / "missing.yaml", "retail")


def test_builder() -> None:
    """History is read only from opted-in BigQuery sources."""
    settings = settle(
        sources=[
            {
                "name": "warehouse",
                "kind": "bigquery",
                "projects": ["acme"],
                "history": {"enabled": True, "days": 3},
            },
            {"name": "logs", "kind": "logs", "project": "acme"},
        ]
    )
    source = warehouse()
    found: dict[str, Any] = {
        "warehouse": parameters.Executor(source, serving.Jobs().submit),
        "logs": serving.Logbook(),
    }
    chosen = wiring.history(settings, found)
    assert set(chosen) == {"warehouse"}
    assert getattr(chosen["warehouse"].check, "__self__", None) is source
    loaded = wiring.packs(settle(packs=["finance"]), fakes.ROOT / "packs")
    with tempfile.TemporaryDirectory() as folder:
        shelf = bundle.Bundle(pathlib.Path(folder))
        made = wiring.builder(
            settings,
            found,
            building.Scribe(),
            shelf,
            loaded=tuple(loaded.values()),
        )
        assert isinstance(made, builder.Builder)
        assert set(made.steps) == {"warehouse", "logs"}
        assert made.steps["logs"].samples
        assert made.steps["warehouse"].history is not None
        assert made.steps["warehouse"].past is None
        assert made.drafter.packs == (loaded["finance"],)
        assert "pan" in str(made.drafter.rules)
        reconciler = wiring.reconciler(found, shelf)
        assert isinstance(reconciler, watcher.Watcher)
        assert len(reconciler.sources) == 2


class Recent(bigquery.Bigquery):
    """A BigQuery source whose history records the days asked for.

    Attributes:
        asked: The days each history call asked for.
    """

    def __init__(self) -> None:
        """Binds the source to a fake client."""
        platform = serving.Platform([])
        super().__init__("warehouse", serving.Engine(None, platform), "a", [])
        self.asked: list[int] = []

    def history(self, days: int) -> tuple[str, ...]:
        """Records the days.

        Args:
            days: How many days back.

        Returns:
            One statement.
        """
        self.asked.append(days)
        return ("SELECT 1",)


def test_history() -> None:
    """The history reader reads the configured number of days."""
    source = Recent()
    settings = settle(
        sources=[
            {
                "name": "warehouse",
                "kind": "bigquery",
                "projects": ["a"],
                "history": {"enabled": True, "days": 5},
            }
        ]
    )
    chosen = wiring.history(settings, {"warehouse": source})
    assert chosen["warehouse"].read() == ("SELECT 1",)
    assert source.asked == [5]


def test_steps() -> None:
    """Mining, the dictionary, sketches and samples are per source."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        history = root / "history.jsonl"
        history.write_text(
            json.dumps({"database": "shop", "sql": "SELECT 1"})
            + "\n"
            + json.dumps({"database": "bank", "sql": "SELECT 2"})
            + "\n",
            encoding="utf-8",
        )
        settings = settle(
            sources=[
                {
                    "name": "shop",
                    "kind": "sqlite",
                    "path": str(root / "shop.sqlite"),
                    "discover": ["history"],
                    "history": {"path": str(history)},
                },
                {
                    "name": "bank",
                    "kind": "sqlite",
                    "path": str(root / "bank.sqlite"),
                    "discover": ["dictionary"],
                },
                {
                    "name": "named",
                    "kind": "logs",
                    "project": "acme",
                    "discover": ["history"],
                    "history": {"path": str(history), "database": "bank"},
                },
                {
                    "name": "quiet",
                    "kind": "sqlite",
                    "path": "quiet.sqlite",
                    "samples": False,
                },
                {
                    "name": "drawn",
                    "kind": "sqlite",
                    "path": "drawn.sqlite",
                    "sketch": True,
                },
            ]
        )
        chosen = wiring.steps(settings, {})
        assert set(chosen) == {"shop", "bank", "named", "drawn"}
        assert chosen["drawn"].sketch and not chosen["drawn"].dictionary
        assert not chosen["shop"].sketch
        assert chosen["drawn"].samples and chosen["shop"].samples
        shop, bank, named = chosen["shop"], chosen["bank"], chosen["named"]
        assert shop.past is not None and not shop.dictionary
        assert [entry.sql for entry in shop.past()] == ["SELECT 1"]
        assert bank.past is None and bank.dictionary
        assert bank.history is None
        assert named.past is not None
        assert [entry.sql for entry in named.past()] == ["SELECT 2"]
        assert wiring.database(settings.sources[3]) == "quiet"
        assert wiring.database(config.Source(name="logs", kind="logs")) is None


def test_toolbox() -> None:
    """Tools serve the bundle; expose false refuses data calls."""
    with tempfile.TemporaryDirectory() as folder:
        shelf = serving.catalog(pathlib.Path(folder))
        issuer = serving.Issuer()
        kit = wiring.toolbox(settle(), shelf, {}, issuer)
        assert kit.credentials is issuer
        assert kit.visibility.cache == 300.0
        meaning = wiring.toolbox(
            settle(server={"expose": False}), shelf, {}, issuer
        )
        assert meaning.credentials is None
        authority = wiring.authority(loopback(), fakes.ENVIRON)
        app = wiring.application(loopback(), kit, authority)
        assert isinstance(app, starlette.applications.Starlette)


def loopback(**blocks: Any) -> config.Config:
    """Configures a loopback server in service mode.

    Args:
        **blocks: More top-level blocks.

    Returns:
        The configuration.
    """
    blocks.setdefault("server", SERVER)
    return settle(access={"mode": "service"}, **blocks)


def test_authority() -> None:
    """User mode delegates sign-in; other modes only validate."""
    plain = wiring.authority(loopback(), fakes.ENVIRON)
    assert plain.vault is None and plain.exchange is None
    assert plain.audience == "http://localhost:8080/mcp"
    spent = oauth.Spent(serving.Ledger())
    vault = keeper()
    delegated = wiring.authority(delegation(), fakes.ENVIRON, vault, spent)
    assert delegated.vault is vault and delegated.spent is spent
    assert delegated.config.client == "client"
    assert delegated.config.url == "https://mcp.acme.com"
    with pytest.raises(errors.Invalid, match="server.url"):
        wiring.authority(settle(access={"mode": "service"}), fakes.ENVIRON)
    with pytest.raises(errors.Invalid, match="server.secret"):
        wiring.authority(settle(server={"url": "http://x"}), {})


def test_authenticator() -> None:
    """Each access mode names its callers its own way."""
    authority = wiring.authority(loopback(), fakes.ENVIRON)
    bearer = wiring.authenticator(delegation(), authority)
    assert isinstance(bearer, callers.Bearer)
    grouped = {"mode": "group", "groups": fakes.GROUPS}
    invoker = settle(access=grouped, deploy=fakes.DEPLOY)
    assert isinstance(wiring.authenticator(invoker, authority), callers.Bearer)
    found = directory.Directory()
    behind = settle(access=grouped, deploy={**fakes.DEPLOY, "number": 42})
    proxy = wiring.authenticator(behind, authority, found)
    assert isinstance(proxy, callers.Proxy)
    assert proxy.directory is found
    assert proxy.audience == (
        "/projects/42/locations/us-central1/services/groundwork"
    )
    assert wiring.audience(behind) == proxy.audience
    forced = settle(access=grouped, deploy={**fakes.DEPLOY, "auth": "iap"})
    with pytest.raises(errors.Invalid, match="deploy.number"):
        wiring.authenticator(forced, authority)
    development = {"principal": "dev@acme.com", "enabled": True}
    alone = loopback(server={**SERVER, "development": development})
    chosen = wiring.authenticator(alone, authority)
    assert isinstance(chosen, callers.Development)
    hosted = {wiring.HOSTED: "groundwork"}
    with pytest.raises(errors.Invalid, match=wiring.ACCEPTED):
        wiring.authenticator(alone, authority, None, hosted)
    accepted = {**hosted, wiring.ACCEPTED: "1"}
    kept = wiring.authenticator(alone, authority, None, accepted)
    assert isinstance(kept, callers.Development)
    assert chosen.authenticate({}).name == "dev@acme.com"
    closed = wiring.authenticator(loopback(), authority)
    with pytest.raises(errors.Denial):
        closed.authenticate({})
    nameless = loopback(server={**SERVER, "development": {"enabled": True}})
    with pytest.raises(errors.Invalid, match="principal"):
        wiring.authenticator(nameless, authority)
    with tempfile.TemporaryDirectory() as folder:
        empty = bundle.Bundle(pathlib.Path(folder))
        kit = wiring.toolbox(alone, empty, {}, None)
        app = wiring.application(alone, kit, authority, chosen)
    assert isinstance(app, starlette.applications.Starlette)


SERVER = {"url": "http://localhost:8080", "secret": "SIGNING"}


def test_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    """By default codes are spent in the configured collection.

    Args:
        monkeypatch: Replaces the Firestore factory.
    """
    asked: list[Any] = []
    ledger = serving.Ledger()
    monkeypatch.setattr(oauth, "collection", remember(asked, ledger))
    settings = settle(
        access={"mode": "user"},
        server={
            "url": "https://mcp.acme.com",
            "secret": "SIGNING",
            "google": {"client": "CLIENT", "secret": "PASSWORD"},
        },
        deploy=fakes.DEPLOY,
    )
    found = wiring.authority(settings, fakes.ENVIRON, keeper())
    assert found.spent is not None and found.spent.store is ledger
    assert asked == [("codes", "acme")]


def test_meter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deployed servers count bytes in Firestore; the others in memory.

    Args:
        monkeypatch: Replaces the Firestore factory.
    """
    asked: list[Any] = []
    counted = budget.Memory()
    monkeypatch.setattr(budget, "collection", remember(asked, counted))
    assert wiring.meter(delegation()) is counted
    deployed = settle(
        access={"mode": "user"},
        server={**SERVER, "spending": "bytes"},
        deploy=fakes.DEPLOY,
    )
    assert wiring.meter(deployed) is counted
    assert asked == [("spending", None), ("bytes", "acme")]
    assert isinstance(wiring.meter(loopback()), budget.Memory)
    grouped = settle(access={"mode": "group", "groups": fakes.GROUPS})
    assert isinstance(wiring.meter(grouped, {}), budget.Memory)
    assert len(asked) == 2
    assert wiring.meter(grouped, {wiring.HOSTED: "groundwork"}) is counted
    assert asked[2:] == [("spending", None)]
    hosted = {wiring.HOSTED: "groundwork"}
    assert isinstance(wiring.meter(loopback(), hosted), budget.Memory)
    with tempfile.TemporaryDirectory() as folder:
        shelf = serving.catalog(pathlib.Path(folder))
        kit = wiring.toolbox(settle(), shelf, {}, None, counter=counted)
        assert kit.budget.meter is counted
        assert kit.budget.limits.budget == 100 * 1024**3
        alone = wiring.toolbox(settle(), shelf, {}, None)
        assert isinstance(alone.budget.meter, budget.Memory)


def test_packs() -> None:
    """Every named pack is loaded and its document kinds found."""
    loaded = wiring.packs(settle(packs=["finance"]), fakes.ROOT / "packs")
    assert set(loaded) == {"finance"}
    assert wiring.genre("statements", loaded).name == "statement"
    assert wiring.genre("filings", loaded).name == "statement"
    with pytest.raises(errors.Invalid, match="no pack"):
        wiring.genre("x", {})


def test_extractor() -> None:
    """The collection's extractor is chosen by name."""
    rules = documents.kind()
    settings = settle(
        documents={
            "a": {"bucket": "gs://x/", "extractor": "gemini"},
            "b": {"bucket": "gs://x/", "extractor": "documentai"},
            "c": {"bucket": "gs://x/", "extractor": "bigquery"},
            "d": {"bucket": "gs://x/", "extractor": "magic"},
        }
    )
    scribe = building.Scribe()
    loaded = wiring.packs(settle(packs=["finance"]), fakes.ROOT / "packs")
    reader = wiring.extractor(
        settings,
        "a",
        rules,
        scribe,
        lambda document: (),
        loaded.values(),
    )
    assert isinstance(reader, gemini.Gemini)
    assert isinstance(reader.writer, redaction.Writer)
    assert reader.writer.writer is scribe
    reader.writer.write("Holder ABCDE1234F")
    assert scribe.prompts == ["Holder [redacted:pan]"]
    for name, message in (
        ("x", "no document collection"),
        ("b", "processor"),
        ("c", "table and a connection"),
        ("d", "unknown"),
    ):
        with pytest.raises(errors.Invalid, match=message):
            wiring.extractor(settings, name, rules)
    with pytest.raises(errors.Invalid, match="page reader"):
        wiring.extractor(settings, "a", rules)


def test_pipeline() -> None:
    """The pipeline reads one collection with the pack's rules.

    The pack's checks.sql always audits the ledger, through the same
    client; the filed facts, when given, are checked against.
    """
    settings = settle(
        packs=["finance"],
        documents={
            "statements": {"bucket": "gs://x/", "readers": fakes.READERS}
        },
    )
    loaded = wiring.packs(settings, fakes.ROOT / "packs")
    extractor = gemini.Gemini(building.Scribe(), lambda document: ())
    book = documents.Memory()
    filed = fakes.Filer().facts
    flow = wiring.pipeline(
        settings, "statements", loaded, extractor, book, filed
    )
    assert isinstance(flow, pipeline.Pipeline)
    assert flow.extractor is extractor
    rules = loaded["finance"].documents["statement"]
    assert flow.schema == rules.schema
    assert flow.xbrl is filed
    assert flow.audit is not None
    assert (flow.audit.client, flow.audit.script) == (book, rules.checks)
    bare = wiring.pipeline(settings, "statements", loaded, extractor, book)
    assert bare.xbrl is None
    assert [policy.name for policy in flow.ledger.policies] == [
        "published",
        "unpublished",
    ]
    assert flow.ledger.policies[1].readers == ("user:auditor@acme.com",)
    unread = settle(
        packs=["finance"], documents={"statements": {"bucket": "gs://x/"}}
    )
    with pytest.raises(errors.Invalid, match="readers.analysts"):
        wiring.pipeline(unread, "statements", loaded, extractor, book)
    with pytest.raises(pydantic.ValidationError, match="group:"):
        settle(
            documents={
                "statements": {
                    "bucket": "gs://x/",
                    "readers": {"analysts": ["analysts@acme.com"]},
                }
            }
        )


def test_recognizer() -> None:
    """A collection's ocr key feeds Document AI's OCR, else refuses."""
    processor = "projects/p/locations/eu/processors/ocr"
    entry = config.Document(bucket="gs://x/", ocr=processor)
    found = wiring.recognizer("statements", entry)
    ocr = getattr(found, "__self__", None)
    assert isinstance(ocr, readers.Ocr)
    assert (ocr.processor, ocr.location) == (processor, "eu")
    assert wiring.location("processor") == "us"
    refuse = wiring.recognizer("statements", config.Document(bucket="x"))
    with pytest.raises(errors.Invalid, match="documents.statements.ocr"):
        refuse(b"%PDF", [2])


def test_library() -> None:
    """The library lists PDFs under the path and reads each once."""
    entry = config.Document(bucket="gs://filings/q/", currency="INR")
    files = fakes.Bucket({"filings/q/acme/a.pdf": fakes.pdf(False)})
    found = wiring.Library("q", entry, files, lambda content, pages: ())
    readings = list(found.readings())
    assert [r.document.uri for r in readings] == ["gs://filings/q/acme/a.pdf"]
    document = readings[0].document
    assert (document.entity, document.pages) == ("acme", 1)
    assert readings[0].basis == "standalone"
    assert found.texts(document) == readings[0].texts
    with pytest.raises(errors.Invalid, match="was not read"):
        found.texts(dataclasses.replace(document, uri="gs://filings/x"))
    loose = config.Document(bucket="filings", currency="INR")
    with pytest.raises(errors.Invalid, match="gs://"):
        list(wiring.Library("q", loose, files, lambda c, p: ()).readings())


def test_evaluation() -> None:
    """Judges, runners and principals follow the plan and settings."""
    assert set(wiring.judges()) == {
        "access",
        "attestation",
        "budget",
        "extraction",
        "grounding",
        "number",
        "ranking",
        "refusal",
        "rows",
        "schema",
        "sets",
    }
    chosen = plans.parse("arms: [full]\nrunner: {kind: local, parallel: 2}")
    assert isinstance(wiring.runner(chosen), local.Local)
    sharded = plans.parse("arms: [full]\nrunner: {kind: cloud}")
    assert isinstance(wiring.runner(sharded, {}), cloud.Cloud)
    settings = settle(
        evaluation={
            "identities": {
                "restricted": {"name": "o@acme.com"},
                "default": {"name": "a@acme.com", "groups": ["finance"]},
            }
        }
    )
    who = wiring.principals(settings)
    assert who(None) == values.Principal("a@acme.com", groups=("finance",))
    assert who("restricted").name == "o@acme.com"
    assert wiring.principals(settle())(None).name == "evaluator"
    with pytest.raises(errors.Invalid, match="identities"):
        who("other")
    arms = {"full": fakes.Arm("full", values.Answer("1"))}
    made = wiring.harness(chosen, arms, who)
    assert isinstance(made, harness.Harness)
    assert set(wiring.judges(["number"])) == {"number", "grounding"}
    picked = wiring.harness(chosen, arms, who, None, wiring.judges([]))
    assert set(picked.judges) == {"grounding"}


def test_suite() -> None:
    """The packs' suites choose judges, adversaries and mutations."""
    loaded = wiring.packs(
        settle(packs=["finance", "retail"]), fakes.ROOT / "packs"
    )
    picked = wiring.suite(loaded)
    assert picked.adversaries == ("absence", "injection")
    assert picked.mutations == ("scale",)
    assert {"number", "attestation", "grounding"} <= set(picked.judges)
    assert wiring.suite({}) == suites.Suite()
    chosen = plans.parse("arms: [full]\nmutations: [visibility, scale]")
    made = wiring.mutations(chosen, picked)
    assert [mutation.name for mutation in made] == ["visibility", "scale"]
    assert isinstance(made[1], scale.Scale)
    unknown = plans.parse("arms: [full]\nmutations: [typo]")
    with pytest.raises(errors.Invalid, match="no mutation"):
        wiring.mutations(unknown, picked)


def test_arms() -> None:
    """Full and stripped call their endpoints; managed its agent."""
    settings = settle(
        access={"mode": "service"},
        server={"url": "https://mcp.acme.com", "secret": "SIGNING"},
        evaluation={
            "endpoints": {"stripped": "https://bare.acme.com/mcp"},
            "managed": "projects/p/locations/l/dataAgents/agentx",
        },
    )
    authority = wiring.authority(settings, fakes.ENVIRON)
    subject = agent.Agent(lambda *arguments: agent.Transcript("x"))
    names = ("full", "stripped", "managed")
    made = wiring.arms(settings, names, authority, subject, serving.Issuer())
    first, bare, third = (made[name] for name in names)
    assert isinstance(first, full.Full)
    assert first.endpoint == "https://mcp.acme.com/mcp"
    assert isinstance(bare, stripped.Stripped)
    assert bare.endpoint == "https://bare.acme.com/mcp"
    assert isinstance(third, managed.Managed)
    client = third.client
    assert isinstance(client, managed.Analytics)
    assert client.agent == "projects/p/locations/l/dataAgents/agentx"
    with pytest.raises(errors.Invalid, match="no arm"):
        wiring.arms(settings, ["other"], authority, subject)
    with pytest.raises(errors.Invalid, match="endpoints.stripped"):
        wiring.endpoint(settle(), "stripped")
    with pytest.raises(errors.Invalid, match="dataAgents"):
        wiring.analytics(settle(), serving.Issuer())


def test_questions() -> None:
    """Synthetic and adversarial pools are generated from the plan."""
    families = fakes.ROOT / "questions" / "families.yaml"
    chosen = plans.parse(
        "arms: [full]\npools:\n"
        f"  synthetic: {{families: {families}}}\n"
        "  adversarial: {adversaries: [absence, needle], count: 2}\n"
    )
    concepts = serving.concepts()
    pools = wiring.questions(settle(), chosen, concepts)
    assert len(pools["synthetic"]) == 8 * 19
    assert len(pools["adversarial"]) == 4
    unknown = plans.parse(
        "arms: [full]\npools: {adversarial: {adversaries: [x], count: 1}}"
    )
    with pytest.raises(errors.Invalid, match="no adversary"):
        wiring.questions(settle(), unknown, concepts)
    extra = plans.parse("arms: [full]\npools: {adversarial: {count: 1}}")
    found = wiring.questions(settle(), extra, concepts, ["absence"])
    assert {q.family for q in found["adversarial"]} == {"absence"}


def test_gold() -> None:
    """The gold pool reads people's questions from a file."""
    with tempfile.TemporaryDirectory() as folder:
        file = pathlib.Path(folder) / "real.yaml"
        file.write_text(
            "questions:\n  - {name: q, text: x, family: needle,"
            " judge: number, gold: {kind: number, value: 7}}\n",
            "utf-8",
        )
        real = settle(evaluation={"real": str(file)})
        bare = plans.parse("arms: [full]")
        found = wiring.questions(real, bare, [])
        assert [q.gold.oracle for q in found["gold"]] == ["authority"]
        named = plans.parse(f"arms: [full]\npools: {{gold: {{path: {file}}}}}")
        assert len(wiring.questions(settle(), named, [])["gold"]) == 1
    assert not wiring.questions(settle(), bare, [])
    empty = plans.parse("arms: [full]\npools: {gold: {}}")
    with pytest.raises(errors.Invalid, match="evaluation.real"):
        wiring.questions(settle(), empty, [])


def test_count() -> None:
    """The families file says how many questions each family asks."""
    with tempfile.TemporaryDirectory() as folder:
        file = pathlib.Path(folder) / "families.yaml"
        file.write_text("instantiation: {count: 3}\n", "utf-8")
        assert wiring.count(file) == 3
        file.write_text("families: []\n", "utf-8")
        assert wiring.count(file) == wiring.COUNT
        with pytest.raises(errors.Invalid):
            wiring.count(pathlib.Path(folder) / "missing.yaml")


def test_policy() -> None:
    """The gate's policy follows deploy.gate."""
    assert wiring.policy(settle()) == gate.Policy()
    deploy = {**fakes.DEPLOY, "gate": {"refusal": {"accuracy": 0.8}}}
    found = wiring.policy(settle(deploy=deploy))
    assert (found.refusals, found.wrong, found.holdout) == (0.8, 0.05, True)
    assert found.sensitivity == 0.8
    strict = {**fakes.DEPLOY, "gate": {"sensitivity": 1.0}}
    assert wiring.policy(settle(deploy=strict)).sensitivity == 1.0


def test_digest() -> None:
    """The hash changes with the configuration and fits the gate."""
    first, second = wiring.digest(settle()), wiring.digest(settle(packs=["a"]))
    assert first != second
    assert gate.HASH.match(first)


def test_commit() -> None:
    """The commit comes from the image's environment, else Git."""
    root = pathlib.Path(".")
    sha = "a" * 40
    assert wiring.commit(root, {"GROUNDWORK_COMMIT": sha}) == sha

    def git(argv: list[str], **options: Any) -> Any:
        """Answers rev-parse.

        Args:
            argv: The command.
            **options: The subprocess options.

        Returns:
            A finished process naming the commit.
        """
        del options
        assert argv[-2:] == ["rev-parse", "HEAD"]
        return types.SimpleNamespace(returncode=0, stdout=f"{sha}\n")

    assert wiring.commit(root, {}, git) == sha

    def broken(argv: list[str], **options: Any) -> Any:
        """Fails like Git outside a repository.

        Args:
            argv: The command.
            **options: The subprocess options.

        Returns:
            A failed process.
        """
        del argv, options
        return types.SimpleNamespace(returncode=128, stdout="")

    with pytest.raises(errors.Invalid, match="not at a Git commit"):
        wiring.commit(root, {}, broken)

    def absent(argv: list[str], **options: Any) -> Any:
        """Fails like a machine without Git.

        Args:
            argv: The command.
            **options: The subprocess options.

        Raises:
            OSError: Always.
        """
        del argv, options
        raise OSError("git")

    with pytest.raises(errors.Invalid, match="cannot ask Git"):
        wiring.commit(root, {}, absent)


def test_release() -> None:
    """The release follows the deploy block and the access mode."""
    grouped = settle(
        access={"mode": "group", "groups": fakes.GROUPS},
        deploy=fakes.DEPLOY,
    )
    found = wiring.release(grouped, "0123abc", "c0ffee42", first=False)
    assert (found.auth, found.mode, found.first) == ("invoker", "group", False)
    assert (
        found.image == "us-central1-docker.pkg.dev/acme/groundwork/groundwork"
    )
    assert found.bundle == "bundle" and found.scheduler.startswith("scheduler")
    assert found.worker == fakes.DEPLOY["worker"]
    assert (found.number, found.groups) == ("", ("analysts@acme.com",))
    iap = settle(
        access={"mode": "group", "groups": fakes.GROUPS},
        deploy={**fakes.DEPLOY, "number": 123},
    )
    assert wiring.release(iap, "0123abc", "c0ffee42").auth == "iap"
    delegated = settle(deploy={**fakes.DEPLOY, "groups": []})
    assert wiring.release(delegated, "0123abc", "c0ffee42").auth == "oauth"
    unscheduled = {**fakes.DEPLOY, "scheduler": None}
    with pytest.raises(errors.Invalid, match="scheduler"):
        wiring.release(settle(deploy=unscheduled), "0123abc", "c0ffee42")
    shared = {**fakes.DEPLOY, "worker": fakes.DEPLOY["account"], "groups": []}
    with pytest.raises(errors.Invalid, match="worker"):
        wiring.release(settle(deploy=shared), "0123abc", "c0ffee42")
    with pytest.raises(errors.Invalid, match="service"):
        wiring.release(
            settle(access={"mode": "service"}, deploy=fakes.DEPLOY),
            "0123abc",
            "c0ffee42",
        )


def test_publisher() -> None:
    """Watch publishes to watch.remote through the given runner."""
    with pytest.raises(errors.Invalid, match="watch.remote"):
        wiring.publisher(settle())
    git = fakes.Git()
    found = wiring.publisher(settle(watch={"remote": "origin"}), git)
    assert isinstance(found, publish.Publisher)
    assert (found.remote, found.run) == ("origin", git)
    assert wiring.publisher(settle(watch={"remote": "o"})).run is (
        publish.execute
    )


def test_execute(monkeypatch: pytest.MonkeyPatch) -> None:
    """Commands run as subprocesses; a missing program exits 127.

    Args:
        monkeypatch: Replaces subprocess.run.
    """
    ran: list[list[str]] = []

    def fake(argv: list[str], check: bool) -> Any:
        """Records the command.

        Args:
            argv: The command.
            check: Whether to raise on failure.

        Returns:
            A finished process.
        """
        assert not check
        ran.append(argv)
        return types.SimpleNamespace(returncode=3)

    monkeypatch.setattr(subprocess, "run", fake)
    assert wiring.execute(["gcloud", "x"]) == 3
    assert wiring.deployer(wiring.execute).run(["a"]) == 3
    assert ran == [["gcloud", "x"], ["a"]]

    def absent(argv: list[str], check: bool) -> Any:
        """Fails like a missing program.

        Args:
            argv: The command.
            check: Whether to raise on failure.

        Raises:
            OSError: Always.
        """
        del argv, check
        raise OSError("missing")

    monkeypatch.setattr(subprocess, "run", absent)
    assert wiring.execute(["missing"]) == 127


def test_listen(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app listens on PORT, or 8080.

    Args:
        monkeypatch: Replaces uvicorn's runner.
    """
    calls: list[dict[str, Any]] = []

    def serve(app: object, **options: Any) -> None:
        """Records how the app would be served.

        Args:
            app: The app.
            **options: The server's options.
        """
        del app
        calls.append(options)

    fake = types.SimpleNamespace(run=serve)
    monkeypatch.setattr(importlib, "import_module", lambda _: fake)
    wiring.listen("app", {"PORT": "9000"})
    wiring.listen("app", {})
    assert [call["port"] for call in calls] == [9000, 8080]


def test_explain() -> None:
    """A failure is classified from what the answer consulted."""
    question = values.Question(
        name="q",
        text="?",
        family="f",
        judge="number",
        gold=values.Gold(kind="number", value=1),
    )
    trial = values.Trial(question, "full")
    answered = values.Verdict(
        trial, "number", False, answer=values.Answer("2", concepts=("a",))
    )
    assert wiring.explain(answered) == (classify.Class.METRIC, ["a"])
    silent = values.Verdict(trial, "number", False)
    assert wiring.explain(silent) == (classify.Class.AGENT, [])


def test_now() -> None:
    """The clock is timezone-aware; the bundle is the configured one."""
    assert wiring.now().tzinfo == datetime.timezone.utc
    assert wiring.shelf(settle()).root == pathlib.Path("bundle")
