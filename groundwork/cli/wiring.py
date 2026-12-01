# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Wiring: the one place that chooses each implementation.

Every other chapter takes its collaborators through constructors.
This module reads the configuration and builds them: sources from
their entry points, credentials for the access mode, the bundle,
search, access, tools and the OAuth authority, the builder and the
watcher, the document pipeline, packs, the evaluation harness, and the
release that ships. Each factory takes the configuration plus the
collaborators a test may want to replace, so every command can run
against fakes and no test reaches a cloud.

Secrets are never in the configuration. It names where each lives,
an environment variable or a Secret Manager resource, and reveal
reads the value only when a factory needs it.

Typical use:

    >>> from groundwork.cli import wiring
    >>> from groundwork.settings import config
    >>> settings = config.Config.model_validate(
    ...     {"version": "0.5", "server": {"secret": "SIGNING"}})
    >>> wiring.reveal(settings.server.secret, "server.secret",
    ...               {"SIGNING": "s" * 32})[:3]
    'sss'
    >>> wiring.policy(settings).refusals
    0.9
    >>> len(wiring.digest(settings))
    40
"""

import dataclasses
import datetime
import hashlib
import importlib
import importlib.metadata
import os
import pathlib
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

import starlette.applications
import yaml

from groundwork.build import builder as builders
from groundwork.build import drafts
from groundwork.build import joins
from groundwork.build import model
from groundwork.bundle import bundle as bundles
from groundwork.bundle import validation
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.credentials import group
from groundwork.credentials import service
from groundwork.credentials import user
from groundwork.credentials import vault as vaults
from groundwork.documents import checks
from groundwork.documents import ledger
from groundwork.documents import locator
from groundwork.documents import normalizer
from groundwork.documents import pipeline as pipelines
from groundwork.documents.extractors import bigquery as generative
from groundwork.documents.extractors import documentai
from groundwork.documents.extractors import gemini
from groundwork.evaluation import harness as harnesses
from groundwork.evaluation import plan as plans
from groundwork.evaluation.adversaries import absence
from groundwork.evaluation.adversaries import injection
from groundwork.evaluation.adversaries import intruder
from groundwork.evaluation.adversaries import needle
from groundwork.evaluation.arms import adk
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import full
from groundwork.evaluation.arms import managed
from groundwork.evaluation.arms import stripped
from groundwork.evaluation.families import generator
from groundwork.evaluation.judges import access as cases
from groundwork.evaluation.judges import attestation
from groundwork.evaluation.judges import budget
from groundwork.evaluation.judges import extraction
from groundwork.evaluation.judges import grounding
from groundwork.evaluation.judges import number
from groundwork.evaluation.judges import ranking
from groundwork.evaluation.judges import refusal
from groundwork.evaluation.judges import rows
from groundwork.evaluation.judges import schema
from groundwork.evaluation.judges import sets
from groundwork.evaluation.runners import cloud
from groundwork.evaluation.runners import local
from groundwork.evolve import classify
from groundwork.packs import pack
from groundwork.release import deploy
from groundwork.release import gate
from groundwork.release import plan as releases
from groundwork.retrieval import search
from groundwork.server import access
from groundwork.server import oauth
from groundwork.server import parameters
from groundwork.server import server
from groundwork.server import tools
from groundwork.settings import config
from groundwork.sources import bigquery
from groundwork.sources import logs
from groundwork.sources import storage
from groundwork.watch import watcher

GROUP = "groundwork.sources"
SCHEME = "gs://"
PRINCIPAL = values.Principal(name="groundwork", human=False)
DEFAULT = "default"
COMMIT = "GROUNDWORK_COMMIT"
PACKS = pathlib.Path("packs")
COUNT = 8
ADVERSARIES: Mapping[str, Callable[[], seams.Adversary]] = {
    "absence": absence.Absence,
    "injection": injection.Injection,
    "intruder": intruder.Intruder,
    "needle": needle.Needle,
}

Connect = Callable[[str, str], object]
Secrets = Callable[[str], str]


@dataclasses.dataclass(frozen=True, slots=True)
class Reading:
    """One document ready for the pipeline: its pages and owner.

    Attributes:
        document: The source document.
        texts: The text layer of each page, in page order.
        entity: The reporting entity's identifier.
        basis: "standalone" or "consolidated".
        currency: The ISO currency code of the statement.
    """

    document: values.Document
    texts: tuple[str, ...]
    entity: str
    basis: str
    currency: str


@dataclasses.dataclass(frozen=True)
class Overrides:
    """The collaborators a caller may supply instead of the real ones.

    Every field left as None is built from the configuration. Tests
    set the fields they need to fakes, so no command reaches a cloud.

    Attributes:
        sources: The sources, by name, instead of the entry points.
        plugins: The source classes, by kind, instead of the entry
            points.
        connect: Builds a source's own client from its kind and
            project.
        identity: The build identity's credentials, for preflight.
        submit: Sends parameterized BigQuery jobs for metrics.
        credentials: Issues callers' credentials for data calls.
        writer: The model that drafts text.
        authority: Issues and validates the server's tokens.
        arms: The evaluation arms, by name.
        serve: Runs the server's web application.
        run: Runs one release command and returns its exit code.
        clock: Reads the current moment, timezone-aware.
        environ: The environment secrets and runners read.
        extractor: Reads figures from document pages.
        book: The ledger's BigQuery client.
        documents: Lists the documents of a collection, by name.
        commit: The bundle commit, instead of asking Git.
        packs: The folder that holds the domain packs.
    """

    sources: Mapping[str, seams.Source] | None = None
    plugins: Mapping[str, Callable[..., Any]] | None = None
    connect: Connect | None = None
    identity: object = None
    submit: parameters.Submit | None = None
    credentials: seams.Credentials | None = None
    writer: seams.Writer | None = None
    authority: oauth.Authority | None = None
    arms: Mapping[str, seams.Arm] | None = None
    serve: Callable[[Any], None] | None = None
    run: Callable[[list[str]], int] | None = None
    clock: Callable[[], datetime.datetime] | None = None
    environ: Mapping[str, str] | None = None
    extractor: seams.Extractor | None = None
    book: ledger.Client | None = None
    documents: Callable[[str], Iterable[Reading]] | None = None
    commit: str | None = None
    packs: pathlib.Path | None = None


def now() -> datetime.datetime:
    """Reads the current moment in UTC.

    Returns:
        The moment, timezone-aware.
    """
    return datetime.datetime.now(datetime.timezone.utc)


def fetch(name: str) -> str:
    """Reads one secret's value from Secret Manager.

    The client library is loaded only here, so configurations that
    keep their secrets in the environment never need it.

    Args:
        name: The secret's resource name, with or without a version;
            without one, the latest version is read.

    Returns:
        The secret's value as text.

    Raises:
        groundwork.core.errors.Invalid: The Secret Manager client
            library is not installed.
    """
    try:
        library = importlib.import_module("google.cloud.secretmanager")
    except ImportError as error:
        raise errors.Invalid(
            "reading a Secret Manager secret needs the"
            " google-cloud-secret-manager library"
        ) from error
    version = name if "/versions/" in name else f"{name}/versions/latest"
    client = library.SecretManagerServiceClient()
    response = client.access_secret_version(request={"name": version})
    return str(response.payload.data.decode("utf-8"))


def reveal(
    reference: str | None,
    label: str,
    environ: Mapping[str, str],
    secrets: Secrets = fetch,
) -> str:
    """Reads the secret a reference names.

    Args:
        reference: An environment variable's name or a Secret
            Manager resource, as the configuration states it.
        label: The configuration key, for messages.
        environ: The environment to read variables from.
        secrets: Reads a Secret Manager secret by resource name.

    Returns:
        The secret's value.

    Raises:
        groundwork.core.errors.Invalid: The key is not set, or the
            variable it names is not set or empty.
    """
    if not reference:
        raise errors.Invalid(f"{label} is not configured")
    if reference.startswith("projects/"):
        return secrets(reference)
    found = environ.get(reference, "")
    if not found:
        raise errors.Invalid(f"{label} names {reference}, which is not set")
    return found


def adc(default: Callable[..., tuple[Any, Any]] | None = None) -> object:
    """Gives the running identity's read-only credentials.

    Builds, syncs and preflight run as this identity: the build/sync
    service account in production, a developer locally.

    Args:
        default: Finds application default credentials; by default
            google.auth.default.

    Returns:
        The credentials, narrowed to the read-only scopes.
    """
    mode = service.Service() if default is None else service.Service(default)
    return mode.issue(PRINCIPAL)


def plugins(name: str = GROUP) -> dict[str, Callable[..., Any]]:
    """Loads the source classes registered under an entry point group.

    Args:
        name: The entry point group.

    Returns:
        Each source class, by the kind it serves.
    """
    return {
        entry.name: entry.load()
        for entry in importlib.metadata.entry_points(group=name)
    }


def reach(kind: str, project: str, identity: object) -> object:
    """Builds a source's own platform client.

    Args:
        kind: The source kind: "bigquery", "logs" or "storage".
        project: The project the client works in.
        identity: The credentials the client runs as.

    Returns:
        The real google-cloud client adapter for the kind.

    Raises:
        groundwork.core.errors.Invalid: The kind has no client.
    """
    if kind == "bigquery":
        return bigquery.reach(identity, project)
    if kind == "logs":
        return logs.reach(identity, project)
    if kind == "storage":
        return storage.reach(identity)
    raise errors.Invalid(f"no client is known for source kind {kind!r}")


def single(entry: config.Source) -> str:
    """Names the one project a BigQuery source is bound to.

    Args:
        entry: The source's configuration.

    Returns:
        The project.

    Raises:
        groundwork.core.errors.Invalid: The source names no project
            or more than one.
    """
    if len(entry.projects) != 1:
        raise errors.Invalid(f"source {entry.name} needs exactly one project")
    return entry.projects[0]


def prefixes(entry: config.Source) -> list[str]:
    """Spells a storage source's prefixes as gs:// URIs.

    Args:
        entry: The source's configuration.

    Returns:
        Each prefix, under the source's bucket unless it names one.

    Raises:
        groundwork.core.errors.Invalid: A prefix names no bucket and
            the source has none.
    """
    found = []
    for prefix in entry.prefixes:
        if prefix.startswith(SCHEME):
            found.append(prefix)
        elif entry.bucket:
            bucket = entry.bucket.removeprefix(SCHEME).rstrip("/")
            path = prefix.lstrip("/")
            found.append(f"{SCHEME}{bucket}/{path}")
        else:
            raise errors.Invalid(f"source {entry.name} needs a bucket")
    return found


def source(
    entry: config.Source, plugin: Callable[..., Any], connect: Connect
) -> seams.Source:
    """Builds one source from its configuration and plugin class.

    Args:
        entry: The source's configuration.
        plugin: The source class its kind's entry point names.
        connect: Builds the source's own client from kind and project.

    Returns:
        The source.

    Raises:
        groundwork.core.errors.Invalid: The kind cannot be configured
            from groundwork.yaml, a key it needs is missing, or the
            plugin does not build a Source.
    """
    if entry.kind == "bigquery":
        project = single(entry)
        found = plugin(
            entry.name, connect(entry.kind, project), project, entry.datasets
        )
    elif entry.kind == "logs":
        if not entry.project:
            raise errors.Invalid(f"source {entry.name} needs a project")
        found = plugin(
            entry.name,
            connect(entry.kind, entry.project),
            entry.project,
            entry.logs,
        )
    elif entry.kind == "storage":
        found = plugin(entry.name, connect(entry.kind, ""), prefixes(entry))
    else:
        raise errors.Invalid(
            f"source {entry.name}: kind {entry.kind} cannot be configured"
            " from groundwork.yaml"
        )
    if not isinstance(found, seams.Source):
        raise errors.Invalid(f"the {entry.kind} plugin builds no Source")
    return found


def sources(
    settings: config.Config,
    classes: Mapping[str, Callable[..., Any]] | None = None,
    connect: Connect | None = None,
    identity: object = None,
) -> dict[str, seams.Source]:
    """Builds every configured source, in configuration order.

    Args:
        settings: The configuration.
        classes: The source class for each kind; by default those
            registered under the groundwork.sources entry points.
        connect: Builds each source's own client from its kind and
            project; by default the real client, running as identity.
        identity: The credentials sources survey with; by default the
            running identity's read-only credentials.

    Returns:
        Each source, by name.

    Raises:
        groundwork.core.errors.Invalid: A kind has no plugin, or a
            source cannot be built from its configuration.
    """
    found = plugins() if classes is None else dict(classes)
    shared: list[object] = [] if identity is None else [identity]

    def default(kind: str, project: str) -> object:
        """Builds a real client as the running identity.

        Args:
            kind: The source kind.
            project: The project the client works in.

        Returns:
            The client.
        """
        if not shared:
            shared.append(adc())
        return reach(kind, project, shared[0])

    chosen = connect or default
    built: dict[str, seams.Source] = {}
    for entry in settings.sources:
        if entry.kind not in found:
            raise errors.Invalid(f"no plugin serves source kind {entry.kind}")
        built[entry.name] = source(entry, found[entry.kind], chosen)
    return built


def executors(
    found: Mapping[str, seams.Source],
    submit: parameters.Submit | None = None,
) -> dict[str, seams.Source]:
    """Lets every BigQuery source run metrics' parameterized SQL.

    Args:
        found: The sources, by name.
        submit: Sends one parameterized job; by default through
            google-cloud-bigquery with the caller's credentials.

    Returns:
        The same sources, each BigQuery one wrapped in an Executor.
    """
    return {
        name: (
            parameters.Executor(entry, submit)
            if isinstance(entry, bigquery.Bigquery)
            else entry
        )
        for name, entry in found.items()
    }


def vault(
    settings: config.Config,
    store: vaults.Store | None = None,
    cipher: vaults.Cipher | None = None,
) -> vaults.Vault:
    """Builds the vault of users' refresh tokens.

    Args:
        settings: The configuration.
        store: Where sealed tokens are kept; by default the
            configured Firestore collection.
        cipher: Seals and opens tokens; by default the configured
            Cloud KMS key.

    Returns:
        The vault.

    Raises:
        groundwork.core.errors.Invalid: No KMS key is configured and
            no cipher is given.
    """
    project = settings.deploy.project if settings.deploy else None
    keep = settings.server.vault
    if cipher is None:
        if not keep.key:
            raise errors.Invalid("user mode needs server.vault.key")
        cipher = vaults.key(keep.key)
    if store is None:
        store = vaults.collection(keep.collection, project)
    return vaults.Vault(store, cipher)


def credentials(
    settings: config.Config,
    environ: Mapping[str, str] | None = None,
    keeper: vaults.Vault | None = None,
    secrets: Secrets = fetch,
) -> seams.Credentials:
    """Builds the credentials mode access.mode names.

    Args:
        settings: The configuration.
        environ: The environment secrets are read from.
        keeper: The vault of refresh tokens, for user mode; by
            default the configured Firestore and KMS vault.
        secrets: Reads a Secret Manager secret by resource name.

    Returns:
        Service, group or user credentials.

    Raises:
        groundwork.core.errors.Invalid: User mode lacks its OAuth
            client references or its vault key.
    """
    mode = settings.access.mode
    if mode == "service":
        return service.Service()
    if mode == "group":
        return group.Group(settings.access.groups)
    found = os.environ if environ is None else environ
    google = settings.server.google
    return user.User(
        keeper or vault(settings),
        reveal(google.client, "server.google.client", found, secrets),
        reveal(google.secret, "server.google.secret", found, secrets),
    )


def writer(
    settings: config.Config,
    role: str = "builder",
    turn: model.Runner | None = None,
) -> model.Model:
    """Builds the model that writes text for one role.

    Args:
        settings: The configuration.
        role: "builder" for build and evolve, "agent" for evaluation.
        turn: Executes one turn; by default through ADK.

    Returns:
        The writer, refusing a provider that egress forbids.
    """
    chosen = (
        settings.models.agent if role == "agent" else settings.models.builder
    )
    return model.Model(
        chosen.model,
        chosen.provider,
        settings.models.egress,
        settings.models.temperature,
        turn,
    )


def shelf(settings: config.Config) -> bundles.Bundle:
    """Opens the bundle the configuration names.

    Args:
        settings: The configuration.

    Returns:
        The bundle.
    """
    return bundles.Bundle(pathlib.Path(settings.bundle.path))


def history(
    settings: config.Config, found: Mapping[str, seams.Source]
) -> dict[str, builders.History]:
    """Reads query history from the sources that opted in.

    Args:
        settings: The configuration.
        found: The sources, by name.

    Returns:
        How to read and check each opted-in BigQuery source's
        history, by source name.
    """
    chosen: dict[str, builders.History] = {}
    for entry in settings.sources:
        table = found.get(entry.name)
        if isinstance(table, parameters.Executor):
            table = table.source
        if entry.history.enabled and isinstance(table, bigquery.Bigquery):

            def read(
                days: int = entry.history.days,
                warehouse: bigquery.Bigquery = table,
            ) -> Sequence[str]:
                """Reads one source's recent query texts.

                Args:
                    days: How many days back to read.
                    warehouse: The source whose history is read.

                Returns:
                    The query texts, newest first.
                """
                return warehouse.history(days)

            chosen[entry.name] = builders.History(read, table.check)
    return chosen


def builder(
    settings: config.Config,
    found: Mapping[str, seams.Source],
    author: seams.Writer,
    bundle: bundles.Bundle,
    clock: Callable[[], datetime.datetime] = now,
) -> builders.Builder:
    """Builds the builder that drafts concepts from the sources.

    Args:
        settings: The configuration.
        found: The sources, by name.
        author: The model that drafts text.
        bundle: The bundle written to.
        clock: Reads the current moment for generated events.

    Returns:
        The builder, with history for every opted-in source.
    """
    return builders.Builder(
        list(found.values()),
        drafts.Drafter(author, settings.bundle.producer, clock),
        joins.Joiner,
        bundle,
        validation.validate,
        history(settings, found),
    )


def reconciler(
    found: Mapping[str, seams.Source],
    bundle: bundles.Bundle,
    clock: Callable[[], datetime.datetime] = now,
) -> watcher.Watcher:
    """Builds the watcher that keeps the bundle true to its sources.

    Args:
        found: The sources, by name.
        bundle: The bundle the concepts live in.
        clock: Reads the current moment.

    Returns:
        The watcher.
    """
    return watcher.Watcher(list(found.values()), bundle, clock)


def toolbox(
    settings: config.Config,
    bundle: bundles.Bundle,
    found: Mapping[str, seams.Source],
    issuer: seams.Credentials | None,
    clock: Callable[[], datetime.datetime] = now,
) -> tools.Tools:
    """Builds the server's tools over the bundle.

    When server.expose is false, the tools serve meaning only: every
    data call is refused, while visibility still asks each source as
    the caller.

    Args:
        settings: The configuration.
        bundle: The bundle.
        found: The sources, by name, BigQuery ones as Executors.
        issuer: Issues callers' credentials.
        clock: Reads the current moment, for freshness.

    Returns:
        The tools.
    """
    visibility = access.Access(
        found, issuer, settings.access.cache.total_seconds()
    )
    return tools.Tools(
        search.Search(bundle.load(), clock),
        bundle,
        found,
        issuer if settings.server.expose else None,
        config.limits(settings),
        visibility,
    )


def authority(
    settings: config.Config,
    environ: Mapping[str, str] | None = None,
    keeper: vaults.Vault | None = None,
    spent: oauth.Spent | None = None,
    exchange: Callable[[str, str], oauth.Grant] | None = None,
    secrets: Secrets = fetch,
) -> oauth.Authority:
    """Builds the OAuth authority in front of the MCP endpoint.

    In user mode it trades Google codes for users' grants, keeps
    their refresh tokens in the vault and spends each code once. In
    the other modes it only issues and validates its own tokens.

    Args:
        settings: The configuration.
        environ: The environment secrets are read from.
        keeper: The vault of refresh tokens, in user mode.
        spent: Records redeemed codes; by default the configured
            Firestore collection, in user mode.
        exchange: Trades a Google code for a grant; by default
            Google's token endpoint, in user mode.
        secrets: Reads a Secret Manager secret by resource name.

    Returns:
        The authority.

    Raises:
        groundwork.core.errors.Invalid: server.url or a needed secret
            is not configured, or the authority refuses them.
    """
    found = os.environ if environ is None else environ
    front = settings.server
    if not front.url:
        raise errors.Invalid("server.url is not configured")
    secret = reveal(front.secret, "server.secret", found, secrets)
    delegated = settings.access.mode == "user"
    client = ""
    if delegated or front.google.client:
        client = reveal(
            front.google.client, "server.google.client", found, secrets
        )
    identity = oauth.Config(
        url=front.url.rstrip("/"),
        secret=secret,
        client=client,
        redirects=front.redirects,
    )
    if not delegated:
        return oauth.Authority(identity, None, None, time.time)
    if exchange is None:
        password = reveal(
            front.google.secret, "server.google.secret", found, secrets
        )
        exchange = oauth.Google(client, password).exchange
    if spent is None:
        project = settings.deploy.project if settings.deploy else None
        spent = oauth.Spent(oauth.collection(front.codes, project))
    return oauth.Authority(
        identity, keeper or vault(settings), exchange, time.time, spent=spent
    )


def application(
    settings: config.Config,
    kit: tools.Tools,
    issuer: oauth.Authority,
) -> starlette.applications.Starlette:
    """Builds the MCP server as a stateless web application.

    Args:
        settings: The configuration.
        kit: The tools.
        issuer: The OAuth authority.

    Returns:
        The ASGI application.

    Raises:
        groundwork.core.errors.Invalid: The transport is not
            streamable HTTP.
    """
    app = server.build(kit, issuer, settings.server.transport)
    return server.web(app, issuer)


def packs(
    settings: config.Config, root: pathlib.Path = PACKS
) -> dict[str, pack.Pack]:
    """Loads and validates every pack the configuration names.

    Args:
        settings: The configuration.
        root: The folder that holds one folder per pack.

    Returns:
        Each pack, by name.

    Raises:
        groundwork.core.errors.Invalid: A pack is missing or invalid.
    """
    return {name: pack.Pack.load(root / name) for name in settings.packs}


def genre(name: str, loaded: Mapping[str, pack.Pack]) -> pack.Kind:
    """Finds the document kind a collection is read as.

    A collection named after a kind, or its plural, uses that kind;
    otherwise the only kind the packs define.

    Args:
        name: The collection's name, such as "statements".
        loaded: The loaded packs.

    Returns:
        The kind.

    Raises:
        groundwork.core.errors.Invalid: No kind, or more than one,
            could serve the collection.
    """
    found = {
        label: entry
        for domain in loaded.values()
        for label, entry in domain.documents.items()
    }
    for label in (name, name.removesuffix("s")):
        if label in found:
            return found[label]
    if len(found) == 1:
        return next(iter(found.values()))
    raise errors.Invalid(f"no pack defines a document kind for {name}")


def extractor(
    settings: config.Config,
    name: str,
    rules: pack.Kind,
    author: seams.Writer | None = None,
    reader: Callable[[values.Document], Sequence[str]] | None = None,
) -> seams.Extractor:
    """Builds the extractor documents.<name>.extractor chooses.

    Args:
        settings: The configuration.
        name: The document collection's name.
        rules: The collection's document kind.
        author: The model the gemini extractor reads pages with.
        reader: Gives a document's page texts, for gemini.

    Returns:
        The gemini, documentai or bigquery extractor.

    Raises:
        groundwork.core.errors.Invalid: The collection or extractor
            is unknown, or an option it needs is missing.
    """
    if name not in settings.documents:
        raise errors.Invalid(f"no document collection named {name!r}")
    entry = settings.documents[name]
    if entry.extractor == "gemini":
        if reader is None:
            raise errors.Invalid("the gemini extractor needs a page reader")
        return gemini.Gemini(author or writer(settings), reader)
    if entry.extractor == "documentai":
        if not entry.processor:
            raise errors.Invalid(f"documents.{name}.processor is not set")
        units = rules.cues.get("units")
        cues = locator.cues(rules.cues, "units") if units else ()
        return documentai.Documentai(documentai.connect(entry.processor), cues)
    if entry.extractor == "bigquery":
        if not entry.table or not entry.connection:
            raise errors.Invalid(
                f"documents.{name} needs a table and a connection"
            )
        return generative.Bigquery(
            generative.connect(),
            entry.table,
            entry.connection,
            settings.models.builder.model,
        )
    raise errors.Invalid(
        f"documents.{name}.extractor {entry.extractor!r} is unknown"
    )


def pipeline(
    settings: config.Config,
    name: str,
    loaded: Mapping[str, pack.Pack],
    reader: seams.Extractor | None = None,
    book: ledger.Client | None = None,
) -> pipelines.Pipeline:
    """Builds the pipeline that reads one collection into the ledger.

    Args:
        settings: The configuration.
        name: The document collection's name.
        loaded: The loaded packs, which hold the document rules.
        reader: The extractor; by default the configured one.
        book: The ledger's BigQuery client; by default the real one,
            billed to the collection's dataset project.

    Returns:
        The pipeline.

    Raises:
        groundwork.core.errors.Invalid: The collection, its kind or
            its extractor cannot be built.
    """
    if name not in settings.documents:
        raise errors.Invalid(f"no document collection named {name!r}")
    rules = genre(name, loaded)
    chosen = reader or extractor(settings, name, rules)
    if book is None:
        dataset = settings.documents[name].dataset
        project = dataset.split(".")[0] if "." in dataset else None
        book = ledger.connect(project)
    return pipelines.Pipeline(
        locator=locator.Locator(rules.cues),
        extractor=chosen,
        normalizer=normalizer.Normalizer(rules.rules),
        checks=checks.Checks(rules.rules),
        ledger=ledger.Ledger(book),
        schema=rules.schema,
    )


def judges() -> dict[str, seams.Judge]:
    """Gathers every judge, by the name questions use.

    Returns:
        The judges, including grounding.
    """
    found: list[seams.Judge] = [
        cases.Access(),
        attestation.Attestation(),
        budget.Budget(),
        extraction.Extraction(),
        grounding.Grounding(),
        number.Number(),
        ranking.Ranking(),
        refusal.Refusal(),
        rows.Rows(),
        schema.Schema(),
        sets.Sets(),
    ]
    return {judge.name: judge for judge in found}


def runner(
    chosen: plans.Plan, environ: Mapping[str, str] | None = None
) -> seams.Runner:
    """Builds the runner the plan names.

    Args:
        chosen: The evaluation plan.
        environ: The environment a Cloud Run task reads its shard
            from.

    Returns:
        A local runner, or a cloud runner for this task's shard.

    Raises:
        groundwork.core.errors.Invalid: The parallelism or the shard
            is invalid.
    """
    if chosen.runner.kind == "cloud":
        return cloud.Cloud(os.environ if environ is None else environ)
    return local.Local(chosen.runner.parallel)


def principals(
    settings: config.Config,
) -> Callable[[str | None], values.Principal]:
    """Maps the identities questions name to principals.

    Args:
        settings: The configuration.

    Returns:
        Gives the principal for an identity, or the default one for
        None.
    """
    identities = settings.evaluation.identities

    def principal(identity: str | None) -> values.Principal:
        """Finds the principal a question runs as.

        Args:
            identity: The test identity's name, or None.

        Returns:
            The principal.

        Raises:
            groundwork.core.errors.Invalid: The identity is not
                configured.
        """
        name = identity or DEFAULT
        if name in identities:
            entry = identities[name]
            return values.Principal(name=entry.name, groups=entry.groups)
        if identity is None:
            return values.Principal(name="evaluator")
        raise errors.Invalid(f"evaluation.identities has no {identity}")

    return principal


def endpoint(settings: config.Config, arm: str) -> str:
    """Finds the MCP endpoint one arm's agent calls.

    Args:
        settings: The configuration.
        arm: The arm's name.

    Returns:
        The endpoint URL.

    Raises:
        groundwork.core.errors.Invalid: No endpoint is configured.
    """
    found = settings.evaluation.endpoints.get(arm)
    if found:
        return found
    if arm == "full" and settings.server.url:
        return settings.server.url.rstrip("/") + oauth.ENDPOINT
    raise errors.Invalid(f"evaluation.endpoints.{arm} is not configured")


def analytics(
    settings: config.Config, issuer: seams.Credentials
) -> managed.Analytics:
    """Builds the client of the managed arm's data agent.

    Args:
        settings: The configuration.
        issuer: Issues each principal's Google credentials.

    Returns:
        The Conversational Analytics client.

    Raises:
        groundwork.core.errors.Invalid: evaluation.managed is not a
            data agent resource name.
    """
    name = settings.evaluation.managed or ""
    parent, marker, agentname = name.rpartition("/dataAgents/")
    if not marker or not parent or not agentname:
        raise errors.Invalid(
            "evaluation.managed must name projects/.../dataAgents/..."
        )
    return managed.Analytics(parent, agentname, issuer.issue)


def arms(
    settings: config.Config,
    names: Sequence[str],
    issuer: oauth.Authority,
    subject: agent.Agent | None = None,
    caller: seams.Credentials | None = None,
) -> dict[str, seams.Arm]:
    """Builds the arms an evaluation compares.

    Args:
        settings: The configuration.
        names: The arms' names, in plan order.
        issuer: Issues each test identity's server token.
        subject: The agent the full and stripped arms share; by
            default ADK on the configured agent model.
        caller: Issues Google credentials for the managed arm.

    Returns:
        Each arm, by name.

    Raises:
        groundwork.core.errors.Invalid: An arm is unknown or its
            endpoint or agent is not configured.
    """
    chosen = subject or adk.default(settings.models.agent.model)
    built: dict[str, seams.Arm] = {}
    for name in names:
        if name == "full":
            built[name] = full.Full(
                chosen, endpoint(settings, name), issuer.issue
            )
        elif name == "stripped":
            built[name] = stripped.Stripped(
                chosen, endpoint(settings, name), issuer.issue
            )
        elif name == "managed":
            mode = caller or credentials(settings)
            built[name] = managed.Managed(analytics(settings, mode))
        else:
            raise errors.Invalid(f"no arm is named {name!r}")
    return built


def harness(
    chosen: plans.Plan,
    built: Mapping[str, seams.Arm],
    who: Callable[[str | None], values.Principal],
    environ: Mapping[str, str] | None = None,
) -> harnesses.Harness:
    """Builds the harness for one plan.

    Args:
        chosen: The evaluation plan.
        built: The arms, by name.
        who: Gives the principal for a question's identity.
        environ: The environment a cloud runner reads its shard from.

    Returns:
        The harness, with every judge and the plan's runner.
    """
    return harnesses.Harness(built, judges(), runner(chosen, environ), who)


def questions(
    settings: config.Config,
    chosen: plans.Plan,
    concepts: Sequence[values.Concept],
) -> dict[str, list[values.Question]]:
    """Gathers the questions of the plan's generated pools.

    The synthetic pool comes from the families file and its finance
    universe; the adversarial pool from the named adversaries over
    the bundle. A gold pool of people's questions has no reader yet,
    so it is left out.

    Args:
        settings: The configuration.
        chosen: The evaluation plan.
        concepts: The bundle's concepts, for the adversaries.

    Returns:
        The questions of each pool, by pool name.

    Raises:
        groundwork.core.errors.Invalid: An adversary is unknown or a
            families file is invalid.
    """
    seed = settings.evaluation.split.seed
    found: dict[str, list[values.Question]] = {}
    for name, pool in chosen.pools.items():
        if name == "synthetic":
            path = pathlib.Path(pool.families or settings.evaluation.questions)
            made = generator.Generator.load(path)
            found[name] = list(made.questions(seed, count(path)))
        elif name == "adversarial":
            attacks: list[values.Question] = []
            for label in pool.adversaries:
                if label not in ADVERSARIES:
                    raise errors.Invalid(f"no adversary is named {label!r}")
                attacker = ADVERSARIES[label]()
                attacks.extend(attacker.attack(concepts, pool.count, seed))
            found[name] = attacks
    return found


def count(path: pathlib.Path) -> int:
    """Reads how many questions each family instantiates.

    Args:
        path: The families file.

    Returns:
        instantiation.count, or eight when the file gives none.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read.
    """
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise errors.Invalid(f"{path}: {error}") from error
    found = (document or {}).get("instantiation", {}).get("count", COUNT)
    return int(found) if isinstance(found, int) else COUNT


def policy(settings: config.Config) -> gate.Policy:
    """States the gate's policy as the configuration sets it.

    Args:
        settings: The configuration.

    Returns:
        The policy; the defaults when there is no deploy block.
    """
    if settings.deploy is None:
        return gate.Policy()
    rules = settings.deploy.gate
    return gate.Policy(
        refusals=rules.refusal.accuracy,
        wrong=rules.refusal.wrong,
        holdout=rules.holdout,
        access=rules.access,
    )


def digest(settings: config.Config) -> str:
    """Hashes the configuration, so a release names what it ran with.

    Args:
        settings: The configuration.

    Returns:
        The first forty hex digits of the SHA-256 of its JSON.
    """
    text = settings.model_dump_json()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:40]


def commit(
    root: pathlib.Path,
    environ: Mapping[str, str] | None = None,
    run: Callable[..., Any] = subprocess.run,
) -> str:
    """Names the bundle commit this process serves or evaluates.

    The image records it in GROUNDWORK_COMMIT; elsewhere Git says.

    Args:
        root: The bundle folder.
        environ: The environment to read GROUNDWORK_COMMIT from.
        run: Runs a command, as subprocess.run does.

    Returns:
        The commit SHA.

    Raises:
        groundwork.core.errors.Invalid: Neither names a commit.
    """
    found = (os.environ if environ is None else environ).get(COMMIT, "")
    if gate.COMMIT.match(found):
        return found
    try:
        done = run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise errors.Invalid(
            f"cannot ask Git for the commit: {error}"
        ) from error
    sha = str(done.stdout).strip()
    if done.returncode != 0 or not gate.COMMIT.match(sha):
        raise errors.Invalid(f"{root} is not at a Git commit")
    return sha


def release(
    settings: config.Config, sha: str, hashed: str, first: bool = True
) -> releases.Release:
    """Plans the release of one evaluated commit.

    Args:
        settings: The configuration.
        sha: The bundle commit the gate judged.
        hashed: The configuration hash the gate judged.
        first: True when the release's triggers do not exist yet.

    Returns:
        The release.

    Raises:
        groundwork.core.errors.Invalid: The configuration may not
            deploy: service mode, no deploy block, no scheduler, or a
            setting the release refuses.
    """
    target = config.deployable(settings)
    if not target.scheduler:
        raise errors.Invalid("deploy.scheduler is not configured")
    mode = settings.access.mode
    auth = target.auth
    if auth is None:
        auth = (
            "oauth"
            if mode == "user"
            else "iap"
            if target.number
            else "invoker"
        )
    registry = f"{target.region}-docker.pkg.dev/{target.project}"
    image = target.image or f"{registry}/groundwork/groundwork"

    folder = settings.bundle.path.removeprefix("./").rstrip("/") or "bundle"
    return releases.Release(
        project=target.project,
        region=target.region,
        service=target.service,
        job=target.job,
        image=image,
        account=target.account,
        commit=sha,
        config=hashed,
        mode=mode,
        auth=auth,
        scheduler=target.scheduler,
        bundle=folder,
        instances=target.instances,
        schedule=dict(settings.watch.schedule),
        first=first,
        number=target.number,
        groups=target.groups,
    )


def execute(argv: list[str]) -> int:
    """Runs one release command, letting it print as it goes.

    Args:
        argv: The command, one argument per element.

    Returns:
        Its exit code; 127 when the program cannot be started.
    """
    try:
        return subprocess.run(argv, check=False).returncode
    except OSError:
        return 127


def deployer(run: Callable[[list[str]], int] = execute) -> deploy.Deployer:
    """Builds the deployer that runs release commands.

    Args:
        run: Runs one command and returns its exit code.

    Returns:
        The deployer.
    """
    return deploy.Deployer(run)


def listen(app: Any, environ: Mapping[str, str] | None = None) -> None:
    """Serves a web application until the process is stopped.

    Cloud Run names the port in PORT; locally it is 8080.

    Args:
        app: The ASGI application.
        environ: The environment to read PORT from.
    """
    found = os.environ if environ is None else environ
    uvicorn = importlib.import_module("uvicorn")
    uvicorn.run(app, host="0.0.0.0", port=int(found.get("PORT", "8080")))


def explain(verdict: values.Verdict) -> tuple[classify.Class, list[str]]:
    """Names why a development trial failed, from its trajectory.

    No question here records the tables its gold reads, so the
    classes that need them are never chosen.

    Args:
        verdict: A failing verdict.

    Returns:
        The class, and the concepts the answer consulted.

    Raises:
        groundwork.core.errors.Invalid: The verdict passed.
    """
    answer = verdict.answer
    consulted = list(answer.concepts) if answer is not None else []
    truth = classify.Truth(tables=())
    cause = classify.classify(verdict, answer, truth, consulted, consulted)
    return cause, consulted
