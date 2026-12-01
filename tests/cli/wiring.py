# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: the wiring builds each implementation from the settings."""

import datetime
import importlib
import pathlib
import subprocess
import tempfile
import types
from typing import Any

import pytest
import starlette.applications

from groundwork.build import builder
from groundwork.bundle import bundle
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import values
from groundwork.credentials import group
from groundwork.credentials import service
from groundwork.credentials import user
from groundwork.credentials import vault as vaults
from groundwork.documents import pipeline
from groundwork.documents.extractors import gemini
from groundwork.evaluation import harness
from groundwork.evaluation import plan as plans
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import full
from groundwork.evaluation.arms import managed
from groundwork.evaluation.arms import stripped
from groundwork.evaluation.runners import cloud
from groundwork.evaluation.runners import local
from groundwork.evolve import classify
from groundwork.release import gate
from groundwork.server import oauth
from groundwork.server import parameters
from groundwork.settings import config
from groundwork.sources import bigquery
from groundwork.sources import logs
from groundwork.sources import storage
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
    assert set(found) >= {"bigquery", "logs", "storage", "xbrl"}


def test_sources() -> None:
    """Each kind is built from its plugin with its own client."""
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

    found = wiring.sources(settings, connect=connect)
    tables = found["warehouse"]
    assert isinstance(tables, bigquery.Bigquery)
    assert tables.datasets == ("sales",) and tables.project == "acme"
    assert isinstance(found["requests"], logs.Logs)
    files = found["files"]
    assert isinstance(files, storage.Storage)
    assert files.prefixes == ("gs://acme/raw/", "gs://other/x/")
    assert asked == [("bigquery", "acme"), ("logs", "acme"), ("storage", "")]


@pytest.mark.parametrize(
    "entry,message",
    [
        ({"kind": "bigquery", "projects": ["a", "b"]}, "one project"),
        ({"kind": "logs"}, "needs a project"),
        ({"kind": "storage", "prefixes": ["raw/"]}, "needs a bucket"),
        ({"kind": "xbrl"}, "cannot be configured"),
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
        settle(access={"mode": "group", "groups": {"a": "r@acme.com"}})
    )
    assert isinstance(mode, group.Group) and mode.accounts == {
        "a": "r@acme.com"
    }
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
    with tempfile.TemporaryDirectory() as folder:
        shelf = bundle.Bundle(pathlib.Path(folder))
        made = wiring.builder(settings, found, building.Scribe(), shelf)
        assert isinstance(made, builder.Builder)
        assert set(made.history) == {"warehouse"}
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
    server = {"url": "http://localhost:8080", "secret": "SIGNING"}
    return settle(access={"mode": "service"}, server=server, **blocks)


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
    reader = wiring.extractor(
        settings, "a", rules, building.Scribe(), lambda document: ()
    )
    assert isinstance(reader, gemini.Gemini)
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
    """The pipeline reads one collection with the pack's rules."""
    settings = settle(
        packs=["finance"],
        documents={"statements": {"bucket": "gs://x/"}},
    )
    loaded = wiring.packs(settings, fakes.ROOT / "packs")
    reader = gemini.Gemini(building.Scribe(), lambda document: ())
    flow = wiring.pipeline(
        settings, "statements", loaded, reader, documents.Memory()
    )
    assert isinstance(flow, pipeline.Pipeline)
    assert flow.extractor is reader
    assert flow.schema == loaded["finance"].documents["statement"].schema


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
        access={"mode": "group", "groups": {"a": "r@acme.com"}},
        deploy=fakes.DEPLOY,
    )
    found = wiring.release(grouped, "0123abc", "c0ffee42", first=False)
    assert (found.auth, found.mode, found.first) == ("invoker", "group", False)
    assert (
        found.image == "us-central1-docker.pkg.dev/acme/groundwork/groundwork"
    )
    assert found.bundle == "bundle" and found.scheduler.startswith("scheduler")
    iap = settle(
        access={"mode": "group", "groups": {"a": "r@acme.com"}},
        deploy={**fakes.DEPLOY, "number": 123},
    )
    assert wiring.release(iap, "0123abc", "c0ffee42").auth == "iap"
    delegated = settle(deploy={**fakes.DEPLOY, "groups": []})
    assert wiring.release(delegated, "0123abc", "c0ffee42").auth == "oauth"
    unscheduled = {**fakes.DEPLOY, "scheduler": None}
    with pytest.raises(errors.Invalid, match="scheduler"):
        wiring.release(settle(deploy=unscheduled), "0123abc", "c0ffee42")
    with pytest.raises(errors.Invalid, match="service"):
        wiring.release(
            settle(access={"mode": "service"}, deploy=fakes.DEPLOY),
            "0123abc",
            "c0ffee42",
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
