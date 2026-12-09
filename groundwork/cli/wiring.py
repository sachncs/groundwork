# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Wiring: the one place that chooses each implementation.

Every other chapter takes its collaborators through constructors.
This module reads the configuration and builds them: sources from
their entry points, credentials for the access mode, the bundle,
search, access, tools, the OAuth authority and the authenticator in
front of the server, every writer wrapped so the packs' patterns are
redacted from its prompts, the builder with its packs, the watcher
and the publisher of its branch, the library a collection's
documents are read from and the pipeline they go through with the
packs' row access policies, the evaluation harness with the packs'
suites and the mutations it tests itself with, the agents that word
questions and explain failures, each on the model its role names
under models, and the release that ships. Each factory takes the
configuration plus the collaborators a test may want to replace, so
every command can run against fakes and no test reaches a cloud.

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
import functools
import hashlib
import importlib
import importlib.metadata
import os
import pathlib
import subprocess
import time
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from typing import Any

import starlette.applications
import yaml

from groundwork.build import builder as builders
from groundwork.build import drafts
from groundwork.build import joins
from groundwork.build import mining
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
from groundwork.documents import assertions
from groundwork.documents import checks
from groundwork.documents import ledger
from groundwork.documents import locator
from groundwork.documents import normalizer
from groundwork.documents import pipeline as pipelines
from groundwork.documents import reader as readers
from groundwork.documents.extractors import bigquery as generative
from groundwork.documents.extractors import documentai
from groundwork.documents.extractors import gemini
from groundwork.evaluation import harness as harnesses
from groundwork.evaluation import plan as plans
from groundwork.evaluation import questions as verified
from groundwork.evaluation import suites
from groundwork.evaluation.agents import paraphrase
from groundwork.evaluation.agents import synthesis
from groundwork.evaluation.adversaries import absence
from groundwork.evaluation.adversaries import injection
from groundwork.evaluation.adversaries import intruder
from groundwork.evaluation.adversaries import needle
from groundwork.evaluation.arms import adk
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import full
from groundwork.evaluation.arms import managed
from groundwork.evaluation.arms import stripped
from groundwork.evaluation.bridge import speaker as speakers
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
from groundwork.evaluation.mutations import attester
from groundwork.evaluation.mutations import description
from groundwork.evaluation.mutations import join
from groundwork.evaluation.mutations import scale
from groundwork.evaluation.mutations import visibility as exposure
from groundwork.evaluation.runners import cloud
from groundwork.evaluation.runners import local
from groundwork.evolve import classify
from groundwork.evolve import triage as triages
from groundwork.packs import pack
from groundwork.packs import redaction
from groundwork.release import deploy
from groundwork.release import gate
from groundwork.release import plan as releases
from groundwork.retrieval import search
from groundwork.server import access
from groundwork.server import budget as budgets
from groundwork.server import directory as directories
from groundwork.server import identity as callers
from groundwork.server import oauth
from groundwork.server import parameters
from groundwork.server import server
from groundwork.server import tools
from groundwork.settings import config
from groundwork.sources import bigquery
from groundwork.sources import logs
from groundwork.sources import storage
from groundwork.watch import drift
from groundwork.watch import publish
from groundwork.watch import watcher

GROUP = "groundwork.sources"
SCHEME = "gs://"
PRINCIPAL = values.Principal(name="groundwork", human=False)
DEFAULT = "default"
COMMIT = "GROUNDWORK_COMMIT"
HOSTED = "K_SERVICE"
ACCEPTED = "GROUNDWORK_DEVELOPMENT_HOSTED"
PACKS = pathlib.Path("packs")
COUNT = 8
LISTING = 10000
PDF = ".pdf"
FILINGS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{entity}.json"
AUDIENCE = "/projects/{}/locations/{}/services/{}"
EVENTS = "events"
ADVERSARIES: Mapping[str, Callable[[], seams.Adversary]] = {
    "absence": absence.Absence,
    "injection": injection.Injection,
    "intruder": intruder.Intruder,
    "needle": needle.Needle,
}
MUTATIONS: Mapping[str, Callable[[], seams.Mutation]] = {
    "attester": attester.Attester,
    "description": description.Description,
    "join": join.Join,
    "scale": scale.Scale,
    "visibility": exposure.Visibility,
}

Connect = Callable[[str, str], object]
Secrets = Callable[[str], str]
Recognize = Callable[[bytes, Sequence[int]], Sequence[str]]
Filings = Callable[[str], Sequence[values.Fact]]
Writers = Callable[[config.Model], seams.Writer]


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
        documents: Lists the documents of a collection, by name,
            instead of reading them from Cloud Storage.
        commit: The bundle commit, instead of asking Git.
        packs: The folder that holds the domain packs.
        files: The Cloud Storage client extract lists and reads
            documents with, instead of one as the running identity.
        ocr: Recognizes pages without a text layer, instead of the
            collection's Document AI processor.
        subject: The agent the full and stripped arms share, and
            that the mutation self-test points at its local servers,
            instead of ADK on models.agent.
        upload: Writes one run file to one gs:// URI, instead of
            Cloud Storage.
        git: Runs one Git command for watch and returns its output.
        directory: Finds a caller's groups behind IAP, instead of
            Cloud Identity.
        models: Builds the writer for one configured model of an
            agent role (paraphraser, synthesizer, solvers, triage),
            instead of ADK.
        drift: The source watch reads the server's drift lines
            through, instead of a Logs source over the service's
            stdout log.
        speaker: Takes the solving model's turns with tools for the
            agent arm of solve, instead of ADK on models.agent.
        meter: Counts each caller's billed BigQuery bytes for serve,
            instead of the one wiring.meter chooses.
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
    files: storage.Client | None = None
    ocr: Recognize | None = None
    subject: agent.Agent | None = None
    upload: Callable[[pathlib.Path, str], None] | None = None
    git: publish.Run | None = None
    directory: directories.Directory | None = None
    models: Writers | None = None
    drift: seams.Source | None = None
    speaker: speakers.Speak | None = None
    meter: budgets.Meter | None = None


@dataclasses.dataclass(frozen=True)
class Crew:
    """The agents that word evaluation questions, and what they reach.

    Attributes:
        paraphraser: Rewords templated questions, if configured.
        synthesizer: Drafts dual questions, if configured.
        solvers: The two solvers of dual questions.
        sources: The sources a dual universe's dataset is found in.
        credentials: The running identity's read-only credentials,
            which the solvers' statements run with.
        limits: The caps every solver's statement obeys.
    """

    paraphraser: paraphrase.Paraphraser | None = None
    synthesizer: synthesis.Synthesizer | None = None
    solvers: tuple[synthesis.Solver, ...] = ()
    sources: Mapping[str, seams.Source] = dataclasses.field(
        default_factory=dict
    )
    credentials: object = None
    limits: values.Limits = values.Limits()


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


def filer(
    entry: config.Source, plugin: Any, environ: Mapping[str, str]
) -> object:
    """Builds an xbrl source through its plugin's build.

    The User-Agent contact is read from the reference sources.<name>.
    agent names, never from the file itself.

    Args:
        entry: The source's configuration.
        plugin: The source class its kind's entry point names, whose
            build makes the source from plain settings.
        environ: The environment the agent reference is read from.

    Returns:
        What the plugin built.

    Raises:
        groundwork.core.errors.Invalid: The plugin has no build, the
            source names no entities or elements, the agent is not
            configured, or build refuses the settings.
    """
    build = getattr(plugin, "build", None)
    if not callable(build):
        raise errors.Invalid(f"the {entry.kind} plugin has no build")
    if not entry.entities or not entry.elements:
        raise errors.Invalid(f"source {entry.name} needs entities, elements")
    contact = reveal(entry.agent, f"sources.{entry.name}.agent", environ)
    url = entry.url or FILINGS
    return build(entry.name, entry.entities, entry.elements, url, contact)


def source(
    entry: config.Source,
    plugin: Callable[..., Any],
    connect: Connect,
    environ: Mapping[str, str] | None = None,
) -> seams.Source:
    """Builds one source from its configuration and plugin class.

    Args:
        entry: The source's configuration.
        plugin: The source class its kind's entry point names.
        connect: Builds the source's own client from kind and project.
        environ: The environment references are read from; by default
            the process's own.

    Returns:
        The source.

    Raises:
        groundwork.core.errors.Invalid: The kind cannot be configured
            from groundwork.yaml, a key it needs is missing, or the
            plugin does not build a Source.
    """
    if entry.kind == "xbrl":
        found = filer(
            entry, plugin, os.environ if environ is None else environ
        )
    elif entry.kind == "bigquery":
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
    elif entry.kind == "sqlite":
        if not entry.path:
            raise errors.Invalid(f"source {entry.name} needs a path")
        found = plugin(entry.name, entry.path)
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
    environ: Mapping[str, str] | None = None,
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
        environ: The environment references, such as an xbrl
            source's agent, are read from.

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
        built[entry.name] = source(entry, found[entry.kind], chosen, environ)
    return built


def filings(found: Mapping[str, seams.Source], name: str) -> Filings:
    """Gives the filed facts of the xbrl source a collection names.

    Args:
        found: The sources, by name.
        name: The xbrl source's name.

    Returns:
        The source's facts method, which reads an entity's facts.

    Raises:
        groundwork.core.errors.Invalid: No source has the name, or it
            reads no XBRL facts.
    """
    method = getattr(found.get(name), "facts", None)
    if not callable(method):
        raise errors.Invalid(f"source {name} reads no XBRL facts")
    reads: Filings = method
    return reads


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
    return compose(settings, chosen, turn)


def agency(
    settings: config.Config, loader: Any = None, timeout: float = adk.TIMEOUT
) -> agent.Agent:
    """Builds the subject agent on the configured agent model.

    The model is chosen as any writer is, so egress applies, and
    handed to ADK as a writer's turn would hand it: a model string on
    Vertex, else ADK's own model class with its serving settings.

    Args:
        settings: The configuration; models.agent and temperature.
        loader: Imports a module by its dotted name, for the model
            class; importlib.import_module when None.
        timeout: Seconds one conversation may take.

    Returns:
        An agent conversing through ADK at the configured
        temperature.

    Raises:
        groundwork.core.errors.Invalid: Egress forbids the model, or
            its provider's package is missing.
    """
    written = compose(settings, settings.models.agent)
    turns = model.Adk() if loader is None else model.Adk(loader)
    chosen = turns.resolve(written.request(""))
    return adk.default(chosen, settings.models.temperature, timeout)


def speaker(settings: config.Config, loader: Any = None) -> speakers.Speaker:
    """Builds the speaker the agent arm of solve talks through.

    The model is models.agent, chosen as any writer is, so egress
    applies, and handed to ADK as a writer's turn would hand it. Its
    reply cap and deadline apply to every turn.

    Args:
        settings: The configuration; models.agent and temperature.
        loader: Imports a module by its dotted name;
            importlib.import_module when None.

    Returns:
        The speaker, at the configured temperature.

    Raises:
        groundwork.core.errors.Invalid: Egress forbids the model, or
            its provider's package is missing.
    """
    loader = loader or importlib.import_module
    written = compose(settings, settings.models.agent)
    chosen = model.Adk(loader).resolve(written.request(""))
    serving = written.serving
    return speakers.Speaker(
        chosen,
        written.name,
        written.temperature,
        serving.reply,
        serving.deadline,
        loader,
    )


def compose(
    settings: config.Config,
    chosen: config.Model,
    turn: model.Runner | None = None,
) -> model.Model:
    """Builds the writer for one configured model.

    Args:
        settings: The configuration, for egress and temperature.
        chosen: The model, such as models.triage.
        turn: Executes one turn; by default through ADK.

    Returns:
        The writer, refusing a provider that egress forbids.
    """
    deadline = chosen.deadline
    return model.Model(
        chosen.model,
        chosen.provider,
        settings.models.egress,
        settings.models.temperature,
        turn,
        model.Serving(
            chosen.endpoint,
            chosen.thinking,
            chosen.window,
            chosen.reply,
            None if deadline is None else deadline.total_seconds(),
        ),
    )


def writers(
    settings: config.Config,
    loaded: Iterable[pack.Pack],
    made: Writers | None = None,
) -> Writers:
    """Gives the factory of the agent roles' writers.

    Args:
        settings: The configuration.
        loaded: The loaded packs, whose patterns redact every prompt.
        made: Builds a writer for one model; by default ADK.

    Returns:
        A factory whose writers redact each prompt first.
    """
    packed = tuple(loaded)

    def build(chosen: config.Model) -> seams.Writer:
        """Builds one role's writer.

        Args:
            chosen: The role's model.

        Returns:
            The writer, behind the packs' redaction.
        """
        found = made(chosen) if made is not None else compose(settings, chosen)
        return redact(found, packed)

    return build


def crew(
    settings: config.Config,
    build: Writers,
    found: Callable[[], Mapping[str, seams.Source]],
    identity: Callable[[], object],
) -> Crew:
    """Builds the agents the configured models name.

    Sources and credentials are reached only when a synthesizer is
    configured, since only its solvers run statements.

    Args:
        settings: The configuration; models names each role.
        build: Builds a role's writer.
        found: Builds the sources.
        identity: Gives the running identity's credentials.

    Returns:
        The crew; a role with no model is absent.
    """
    roles = settings.models
    team = Crew(
        paraphraser=(
            None
            if roles.paraphraser is None
            else paraphrase.Paraphraser(build(roles.paraphraser))
        )
    )
    if roles.synthesizer is None:
        return team
    return dataclasses.replace(
        team,
        synthesizer=synthesis.Synthesizer(build(roles.synthesizer)),
        solvers=tuple(
            synthesis.Solver(build(solver)) for solver in roles.solvers
        ),
        sources=found(),
        credentials=identity(),
        limits=config.limits(settings),
    )


def universe(path: pathlib.Path, name: str) -> str | None:
    """Reads the dataset a families file names for a universe.

    Args:
        path: The families file.
        name: The universe, such as "retail".

    Returns:
        The universe's dataset, such as "project.dataset", or None
        when the file names none.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read.
    """
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise errors.Invalid(f"{path}: {error}") from error
    found = ((document or {}).get("universes") or {}).get(name)
    return found if isinstance(found, str) else None


def holder(
    settings: config.Config,
    found: Mapping[str, seams.Source],
    dataset: str,
) -> seams.Source:
    """Finds the configured BigQuery source that holds a dataset.

    Args:
        settings: The configuration.
        found: The built sources, by name.
        dataset: The dataset, as "project.dataset".

    Returns:
        The source.

    Raises:
        groundwork.core.errors.Invalid: No configured BigQuery source
            binds the dataset.
    """
    for entry in settings.sources:
        if entry.kind != "bigquery" or entry.name not in found:
            continue
        bound = {
            f"{project}.{name}"
            for project in entry.projects
            for name in entry.datasets
        }
        if dataset in bound:
            return found[entry.name]
    raise errors.Invalid(f"no bigquery source binds {dataset}")


def dual(
    settings: config.Config, team: Crew, path: pathlib.Path
) -> synthesis.Dual | None:
    """Builds the dual synthesis over the families' retail universe.

    Args:
        settings: The configuration.
        team: The agents.
        path: The families file, which names the universe's dataset.

    Returns:
        The synthesis, or None when no synthesizer is configured.

    Raises:
        groundwork.core.errors.Invalid: The file names no retail
            universe, no source binds its dataset, or the solvers
            are not two different models.
    """
    if team.synthesizer is None:
        return None
    dataset = universe(path, "retail")
    if dataset is None:
        raise errors.Invalid(f"{path} names no retail universe")
    return synthesis.Dual(
        synthesizer=team.synthesizer,
        solvers=team.solvers,
        source=holder(settings, team.sources, dataset),
        dataset=dataset,
        credentials=team.credentials,
        limits=team.limits,
    )


def triage(settings: config.Config, build: Writers) -> triages.Triage | None:
    """Builds evolve's triage, when models.triage names a model.

    Args:
        settings: The configuration.
        build: Builds a role's writer.

    Returns:
        The triage, or None when no model is configured.
    """
    chosen = settings.models.triage
    return None if chosen is None else triages.Triage(build(chosen))


def redact(
    author: seams.Writer, loaded: Iterable[pack.Pack]
) -> redaction.Writer:
    """Wraps a writer so the packs' patterns redact every prompt.

    Every writer the commands build goes through here, so no text a
    pack forbids reaches a model: not a drafting prompt, a query
    history shape nor a document page.

    Args:
        author: The writer.
        loaded: The loaded packs, whose patterns apply.

    Returns:
        The writer, redacting each prompt before delegating it.
    """
    chosen = redaction.Redactor.gather(tuple(loaded))
    return redaction.Writer(author, chosen)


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


def database(entry: config.Source) -> str | None:
    """Names the database whose past questions a source mines.

    Args:
        entry: The source's configuration.

    Returns:
        history.database when set; for a sqlite source, its file's
        name without the suffix; otherwise None, for every line.
    """
    if entry.history.database:
        return entry.history.database
    if entry.kind == "sqlite" and entry.path:
        return pathlib.Path(entry.path).stem
    return None


def steps(
    settings: config.Config, found: Mapping[str, seams.Source]
) -> dict[str, builders.Steps]:
    """Chooses the optional build steps of each source.

    Args:
        settings: The configuration.
        found: The sources, by name.

    Returns:
        The steps of every source that opted in to one: drafting
        metrics from BigQuery history, mining past questions,
        proposing definitions from the data dictionary, sketching
        its columns' values and sampling its text columns' short
        values, by name.
    """
    read = history(settings, found)
    chosen: dict[str, builders.Steps] = {}
    for entry in settings.sources:
        past = None
        if "history" in entry.discover and entry.history.path:
            past = functools.partial(
                mining.read, pathlib.Path(entry.history.path), database(entry)
            )
        proposing = "dictionary" in entry.discover
        drawn = entry.sketch or entry.samples
        if entry.name in read or past is not None or proposing or drawn:
            chosen[entry.name] = builders.Steps(
                history=read.get(entry.name),
                past=past,
                dictionary=proposing,
                sketch=entry.sketch,
                samples=entry.samples,
            )
    return chosen


def builder(
    settings: config.Config,
    found: Mapping[str, seams.Source],
    author: seams.Writer,
    bundle: bundles.Bundle,
    clock: Callable[[], datetime.datetime] = now,
    loaded: Sequence[pack.Pack] = (),
) -> builders.Builder:
    """Builds the builder that drafts concepts from the sources.

    The packs come in with the drafter, so the build publishes their
    glossaries and metrics and applies their sensitivity rules.

    Args:
        settings: The configuration.
        found: The sources, by name.
        author: The model that drafts text.
        bundle: The bundle written to.
        clock: Reads the current moment for generated events.
        loaded: The loaded domain packs.

    Returns:
        The builder, with the optional steps every source opted in
        to.

    Raises:
        groundwork.core.errors.Invalid: A pack's sensitivity rules
            are malformed.
    """
    return builders.Builder(
        list(found.values()),
        drafts.Drafter(
            author, settings.bundle.producer, clock, packs=tuple(loaded)
        ),
        joins.Joiner,
        bundle,
        validation.validate,
        steps(settings, found),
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


def monitor(
    settings: config.Config,
    reader: seams.Source | None = None,
    identity: object = None,
) -> drift.Monitor | None:
    """Builds what reads the server's drift lines for the watch job.

    The lines are read from the stdout log of the Cloud Run service
    deploy.service, in deploy.project, within server.limits.window.

    Args:
        settings: The configuration.
        reader: The source to read through; by default a Logs source
            over the service's stdout log, running as identity.
        identity: The credentials the logs are read with; when the
            Logs source is built here, by default the running
            identity's read-only credentials.

    Returns:
        The monitor, or None when nothing is deployed.
    """
    target = settings.deploy
    if target is None:
        return None
    if reader is None:
        identity = identity if identity is not None else adc()
        client = logs.reach(identity, target.project)
        reader = logs.Logs(EVENTS, client, target.project, [drift.LOG])
    return drift.Monitor(
        reader, target.service, identity, config.limits(settings)
    )


def toolbox(
    settings: config.Config,
    bundle: bundles.Bundle,
    found: Mapping[str, seams.Source],
    issuer: seams.Credentials | None,
    clock: Callable[[], datetime.datetime] = now,
    counter: budgets.Meter | None = None,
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
        clock: Reads the current moment, for freshness and for the
            day a caller's BigQuery bytes are charged to.
        counter: Counts each caller's billed BigQuery bytes, by day;
            by default in this process's memory.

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
        budgets.Budget(config.limits(settings), counter),
        visibility,
    )


def meter(
    settings: config.Config, environ: Mapping[str, str] | None = None
) -> budgets.Meter:
    """Chooses where serve counts each caller's billed BigQuery bytes.

    A deployed server counts in the server.spending Firestore
    collection, so every instance holds a caller to one budget: in
    user mode always, where the spent authorization codes are already
    kept in Firestore, and in group mode when the server runs on
    Cloud Run (K_SERVICE is set). A server run locally in group mode,
    and one in service mode, which is never deployed, count in this
    process's memory.

    Args:
        settings: The configuration.
        environ: The environment; by default the process's.

    Returns:
        The meter.
    """
    found = os.environ if environ is None else environ
    mode = settings.access.mode
    if mode == "service" or (mode == "group" and HOSTED not in found):
        return budgets.Memory()
    project = settings.deploy.project if settings.deploy else None
    return budgets.collection(settings.server.spending, project)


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


def auth(settings: config.Config) -> str:
    """Names how callers reach the service, as deploy.auth sets it.

    Args:
        settings: The configuration.

    Returns:
        deploy.auth when set; otherwise "oauth" in user mode, and in
        the other modes "iap" when deploy.number is set, else
        "invoker".
    """
    target = settings.deploy
    if target is not None and target.auth is not None:
        return target.auth
    if settings.access.mode == "user":
        return "oauth"
    return "iap" if target is not None and target.number else "invoker"


def audience(settings: config.Config) -> str:
    """Names the audience IAP signs its assertions for.

    It is Cloud Run's format for IAP on a service:
    /projects/NUMBER/locations/REGION/services/NAME.

    Args:
        settings: The configuration.

    Returns:
        The audience, from deploy.number, region and service.

    Raises:
        groundwork.core.errors.Invalid: There is no deploy block or
            it names no project number.
    """
    target = settings.deploy
    if target is None or not target.number:
        raise errors.Invalid("IAP needs deploy.number for its audience")
    return AUDIENCE.format(target.number, target.region, target.service)


def issuing(settings: config.Config) -> bool:
    """Reports whether this server issues its own tokens.

    User mode, and group mode behind run.invoker, sign callers in
    with the server's own tokens. Service mode and group mode behind
    IAP name callers another way, so they need no signing secret,
    Google client or vault.

    Args:
        settings: The configuration.

    Returns:
        True when the OAuth authority must be built.
    """
    mode = settings.access.mode
    return mode == "user" or (mode == "group" and auth(settings) != "iap")


def anonymous(principal: values.Principal) -> str:
    """Gives no token, for servers that name callers another way.

    Args:
        principal: The caller; unused, since no token is sent.

    Returns:
        An empty token.
    """
    del principal  # Unused: no token is issued.
    return ""


def authenticator(
    settings: config.Config,
    issuer: oauth.Authority | None,
    directory: directories.Directory | None = None,
    environ: Mapping[str, str] | None = None,
) -> callers.Authenticator:
    """Chooses who names each request's caller, by access mode.

    User mode, and group mode behind run.invoker, read this server's
    own OAuth tokens. Group mode behind IAP reads IAP's assertion and
    asks the directory for the caller's groups. Service mode names
    server.development's principal, and only when it is enabled.
    Development callers have no identity of their own, so on a
    hosted service (HOSTED is set) they are refused unless the
    environment sets ACCEPTED to "1", accepting that every request
    runs as that one principal behind whatever gate is in front.

    Args:
        settings: The configuration.
        issuer: The OAuth authority, for bearer tokens; None in the
            modes that do not issue them.
        directory: Finds a caller's groups; by default Cloud Identity.
        environ: The process environment; empty when not given.

    Returns:
        The authenticator.

    Raises:
        groundwork.core.errors.Invalid: Development callers are
            enabled with no principal, or on a hosted service without
            ACCEPTED; IAP has no audience; or bearer tokens are
            needed but no authority is given.
    """
    mode = settings.access.mode
    if mode == "service":
        chosen = settings.server.development
        if chosen.enabled and not chosen.principal:
            raise errors.Invalid("server.development.principal is not set")
        hosting = environ or {}
        if (
            chosen.enabled
            and hosting.get(HOSTED)
            and hosting.get(ACCEPTED) != "1"
        ):
            raise errors.Invalid(
                "development callers on a hosted service run every request"
                f" as {chosen.principal}; set {ACCEPTED}=1 to accept that"
            )
        principal = values.Principal(name=chosen.principal or "development")
        return callers.Development(principal, chosen.enabled)
    if mode == "group" and auth(settings) == "iap":
        found = directory or directories.Directory()
        return callers.Proxy(audience(settings), found)
    if issuer is None:
        raise errors.Invalid("bearer tokens need the OAuth authority")
    return callers.Bearer(issuer)


def application(
    settings: config.Config,
    kit: tools.Tools,
    issuer: oauth.Authority | None,
    guard: callers.Authenticator | None = None,
) -> starlette.applications.Starlette:
    """Builds the MCP server as a stateless web application.

    Args:
        settings: The configuration.
        kit: The tools.
        issuer: The OAuth authority; None in the modes that do not
            issue tokens.
        guard: Names each request's caller; by default a bearer over
            the authority. Only a bearer gets the OAuth routes.

    Returns:
        The ASGI application.
    """
    app = server.build(kit, issuer, settings.server.transport, guard)
    return server.web(app, issuer, guard, settings.server.url)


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


def collection(settings: config.Config, name: str) -> config.Document:
    """Finds one document collection's settings.

    Args:
        settings: The configuration.
        name: The collection's name.

    Returns:
        documents.<name>.

    Raises:
        groundwork.core.errors.Invalid: No collection has the name.
    """
    if name not in settings.documents:
        raise errors.Invalid(f"no document collection named {name!r}")
    return settings.documents[name]


def files(identity: object = None) -> storage.Client:
    """Builds the Cloud Storage client extract reads documents with.

    Args:
        identity: The credentials it runs as; by default the running
            identity's read-only credentials, the worker's in a job.

    Returns:
        The client.
    """
    return storage.reach(adc() if identity is None else identity)


def location(processor: str) -> str:
    """Reads a Document AI processor's region from its name.

    Args:
        processor: The processor's resource name, such as
            "projects/p/locations/eu/processors/x".

    Returns:
        The region, or "us" when the name gives none.
    """
    _, marker, rest = processor.partition("/locations/")
    return rest.split("/", 1)[0] if marker and rest else "us"


def recognizer(name: str, entry: config.Document) -> Recognize:
    """Chooses how a collection's pages without text are read.

    Args:
        name: The collection's name, for messages.
        entry: The collection's settings.

    Returns:
        Document AI's Enterprise OCR over documents.<name>.ocr, or,
        when it is not set, a recognizer that refuses.
    """
    if entry.ocr:
        return readers.Ocr(entry.ocr, location(entry.ocr)).recognize

    def refuse(content: bytes, pages: Sequence[int]) -> Sequence[str]:
        """Refuses to read scanned pages without a processor.

        Args:
            content: The PDF's bytes; unused.
            pages: The pages that have no text layer.

        Raises:
            groundwork.core.errors.Invalid: Always.
        """
        del content
        raise errors.Invalid(
            f"pages {list(pages)} have no text layer and"
            f" documents.{name}.ocr is not set"
        )

    return refuse


class Library:
    """Reads one collection's PDFs from Cloud Storage, page by page.

    Each PDF lies in a folder named for its reporting entity, directly
    under the collection's bucket path. Its bytes are read once: their
    digest names the document, and the reader takes each page's text
    layer, sending pages that have none to OCR. The pages are kept,
    so an extractor that reads page text asks no one again.

    Attributes:
        name: The collection's name.
        entry: The collection's settings.
        client: Lists and reads objects, as the running identity.
        ocr: Recognizes pages that have no text layer.
        pages: The page texts read so far, by document URI.
    """

    def __init__(
        self,
        name: str,
        entry: config.Document,
        client: storage.Client,
        ocr: Recognize,
    ) -> None:
        """Prepares the library; nothing is read yet.

        Args:
            name: The collection's name.
            entry: The collection's settings.
            client: Lists and reads objects.
            ocr: Recognizes pages that have no text layer.
        """
        self.name = name
        self.entry = entry
        self.client = client
        self.ocr = ocr
        self.pages: dict[str, tuple[str, ...]] = {}

    def readings(self) -> Iterator[Reading]:
        """Reads every PDF of the collection, in name order.

        Side effects: lists the bucket path once, at most LISTING
        objects, and downloads each PDF once.

        Yields:
            Each PDF's reading, as the pipeline takes it.

        Raises:
            groundwork.core.errors.Invalid: The currency is not set,
                the bucket is not a gs:// URI, a PDF lies outside an
                entity's folder, or a PDF cannot be read.
        """
        if not self.entry.currency:
            raise errors.Invalid(f"documents.{self.name}.currency is not set")
        try:
            bucket, path = storage.split(self.entry.bucket)
        except errors.Breach as error:
            raise errors.Invalid(f"documents.{self.name}: {error}") from error
        under = path.rstrip("/") + "/" if path.strip("/") else ""
        found = self.client.scan(bucket, under, LISTING)
        for blob in sorted(found, key=lambda entry: entry.name):
            if blob.name.lower().endswith(PDF):
                yield self.read(bucket, blob, blob.name[len(under) :])

    def read(self, bucket: str, blob: storage.Blob, relative: str) -> Reading:
        """Reads one PDF into a reading.

        Args:
            bucket: The bucket.
            blob: The PDF's object.
            relative: Its name below the collection's path.

        Returns:
            The reading, with every page's text.

        Raises:
            groundwork.core.errors.Invalid: The PDF lies outside an
                entity's folder, or it cannot be read.
        """
        uri = f"{SCHEME}{bucket}/{blob.name}"
        entity, _, rest = relative.partition("/")
        if not entity or not rest:
            raise errors.Invalid(
                f"{uri} lies in no folder named for an entity"
            )
        content = self.client.read(bucket, blob.name, max(blob.size, 1))
        hashed = hashlib.sha256(content).hexdigest()
        document = values.Document(uri=uri, digest=hashed, entity=entity)
        text = readers.Reader(lambda address: content, self.ocr).read(document)
        self.pages[uri] = text.pages
        return Reading(
            dataclasses.replace(document, pages=len(text.pages)),
            text.pages,
            entity,
            self.entry.basis,
            self.entry.currency,
        )

    def texts(self, document: values.Document) -> Sequence[str]:
        """Gives the page texts of a document this library read.

        Args:
            document: The document.

        Returns:
            Its page texts, in page order.

        Raises:
            groundwork.core.errors.Invalid: The library has not read
                the document.
        """
        if document.uri not in self.pages:
            raise errors.Invalid(f"{document.uri} was not read")
        return self.pages[document.uri]


def extractor(
    settings: config.Config,
    name: str,
    rules: pack.Kind,
    author: seams.Writer | None = None,
    reader: Callable[[values.Document], Sequence[str]] | None = None,
    loaded: Iterable[pack.Pack] = (),
) -> seams.Extractor:
    """Builds the extractor documents.<name>.extractor chooses.

    Args:
        settings: The configuration.
        name: The document collection's name.
        rules: The collection's document kind.
        author: The model the gemini extractor reads pages with; it
            is wrapped so the packs' patterns redact every prompt.
        reader: Gives a document's page texts, for gemini.
        loaded: The loaded packs, whose patterns redact the pages
            the gemini extractor sends.

    Returns:
        The gemini, documentai or bigquery extractor.

    Raises:
        groundwork.core.errors.Invalid: The collection or extractor
            is unknown, or an option it needs is missing.
    """
    entry = collection(settings, name)
    if entry.extractor == "gemini":
        if reader is None:
            raise errors.Invalid("the gemini extractor needs a page reader")
        scribe = redact(author or writer(settings), loaded)
        return gemini.Gemini(scribe, reader)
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
    filed: Filings | None = None,
) -> pipelines.Pipeline:
    """Builds the pipeline that reads one collection into the ledger.

    The pack's checks.sql always runs against the loaded facts, and
    the filed XBRL facts, when given, are checked against (V7). The
    ledger carries the packs' row access policies, granted to the
    principals documents.<name>.readers names for each role.

    Args:
        settings: The configuration.
        name: The document collection's name.
        loaded: The loaded packs, which hold the document rules.
        reader: The extractor; by default the configured one.
        book: The ledger's BigQuery client; by default the real one,
            in the collection's project.
        filed: Gives an entity's filed facts, from the xbrl source
            documents.<name>.xbrl names; None when it names none.

    Returns:
        The pipeline.

    Raises:
        groundwork.core.errors.Invalid: The collection, its kind or
            its extractor cannot be built, or a pack's policy grants a
            role the collection names no reader for.
    """
    entry = collection(settings, name)
    rules = genre(name, loaded)
    chosen = reader or extractor(settings, name, rules, loaded=loaded.values())
    client = book or ledger.connect(entry.project)
    return pipelines.Pipeline(
        locator=locator.Locator(rules.cues),
        extractor=chosen,
        normalizer=normalizer.Normalizer(rules.rules),
        checks=checks.Checks(rules.rules),
        ledger=ledger.Ledger(
            client, policies=grants(name, entry, loaded.values())
        ),
        schema=rules.schema,
        xbrl=filed,
        audit=assertions.Assertions(client, rules.checks),
    )


def grants(
    name: str, entry: config.Document, loaded: Iterable[pack.Pack]
) -> tuple[ledger.Policy, ...]:
    """Grants the packs' row access policies to configured readers.

    A pack names only the role a policy grants; who holds the role is
    documents.<name>.readers, never the pack.

    Args:
        name: The collection's name, for messages.
        entry: The collection's settings.
        loaded: The loaded packs.

    Returns:
        Each pack's policies, in pack order, with their readers.

    Raises:
        groundwork.core.errors.Invalid: A policy's role has no reader,
            so its rows would be granted to no one.
    """
    found: list[ledger.Policy] = []
    for domain in loaded:
        for rule in domain.sensitivity.policies:
            granted = tuple(entry.readers.get(rule.readers, ()))
            if not granted:
                raise errors.Invalid(
                    f"documents.{name}.readers.{rule.readers} is not set,"
                    f" but the {domain.name} pack's policy {rule.name}"
                    " grants it"
                )
            found.append(
                ledger.Policy(rule.name, rule.table, rule.filter, granted)
            )
    return tuple(found)


def judges(names: Collection[str] | None = None) -> dict[str, seams.Judge]:
    """Gathers the judges, by the name questions use.

    Args:
        names: The judges wanted, such as those the packs' suites and
            the questions name; None for every judge. Grounding is
            always included, since the harness rules with it.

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
    if names is None:
        return {judge.name: judge for judge in found}
    wanted = {harnesses.GROUNDING, *names}
    return {judge.name: judge for judge in found if judge.name in wanted}


def suite(loaded: Mapping[str, pack.Pack]) -> suites.Suite:
    """Picks the judges, adversaries and mutations the packs ask for.

    Args:
        loaded: The loaded packs.

    Returns:
        Every pack's choices together, each name once, in pack order.

    Raises:
        groundwork.core.errors.Invalid: A pack names a judge, or a
            "by" adversary or mutation, the code does not provide.
    """
    available = suites.Suite(
        judges=tuple(judges()),
        adversaries=tuple(ADVERSARIES),
        mutations=tuple(MUTATIONS),
    )
    chosen = [suites.select(entry, available) for entry in loaded.values()]
    return suites.Suite(
        judges=tuple(dict.fromkeys(n for c in chosen for n in c.judges)),
        adversaries=tuple(
            dict.fromkeys(n for c in chosen for n in c.adversaries)
        ),
        mutations=tuple(dict.fromkeys(n for c in chosen for n in c.mutations)),
    )


def mutations(
    chosen: plans.Plan, picked: suites.Suite
) -> list[seams.Mutation]:
    """Builds the mutations the self-test applies.

    Args:
        chosen: The evaluation plan, whose mutations come first.
        picked: The packs' suite, whose mutations follow.

    Returns:
        One mutation per name, each once.

    Raises:
        groundwork.core.errors.Invalid: The plan names a mutation the
            code does not provide.
    """
    names = dict.fromkeys((*chosen.mutations, *picked.mutations))
    for name in names:
        if name not in MUTATIONS:
            raise errors.Invalid(f"no mutation is named {name!r}")
    return [MUTATIONS[name]() for name in names]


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
    issuer: oauth.Authority | None,
    subject: agent.Agent | None = None,
    caller: seams.Credentials | None = None,
) -> dict[str, seams.Arm]:
    """Builds the arms an evaluation compares.

    Args:
        settings: The configuration.
        names: The arms' names, in plan order.
        issuer: Issues each test identity's server token; None when
            the server names callers another way.
        subject: The agent the full and stripped arms share; by
            default ADK on the configured agent model.
        caller: Issues Google credentials for the managed arm.

    Returns:
        Each arm, by name.

    Raises:
        groundwork.core.errors.Invalid: An arm is unknown or its
            endpoint or agent is not configured.
    """
    minting = issuer.issue if issuer is not None else anonymous
    chosen = subject or agency(settings)
    built: dict[str, seams.Arm] = {}
    for name in names:
        if name == "full":
            built[name] = full.Full(chosen, endpoint(settings, name), minting)
        elif name == "stripped":
            built[name] = stripped.Stripped(
                chosen, endpoint(settings, name), minting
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
    panel: Mapping[str, seams.Judge] | None = None,
) -> harnesses.Harness:
    """Builds the harness for one plan.

    Args:
        chosen: The evaluation plan.
        built: The arms, by name.
        who: Gives the principal for a question's identity.
        environ: The environment a cloud runner reads its shard from.
        panel: The judges, by name; by default every judge.

    Returns:
        The harness, with the judges and the plan's runner.
    """
    found = judges() if panel is None else panel
    return harnesses.Harness(built, found, runner(chosen, environ), who)


def questions(
    settings: config.Config,
    chosen: plans.Plan,
    concepts: Sequence[values.Concept],
    extra: Sequence[str] = (),
    team: Crew | None = None,
    notify: Callable[[generator.Batch], None] | None = None,
) -> dict[str, list[values.Question]]:
    """Gathers the questions of the plan's pools.

    The synthetic pool comes from the families file and its finance
    universe; the adversarial pool from the plan's adversaries, then
    the packs', over the bundle; the gold pool from people's verified
    questions, at the plan's path or evaluation.real. The gold pool
    is read whenever evaluation.real is set, even if the plan names
    no gold pool. The crew's paraphraser rewords the synthetic
    questions, and its synthesis words the dual families.

    Args:
        settings: The configuration.
        chosen: The evaluation plan.
        concepts: The bundle's concepts, for the adversaries.
        extra: The adversaries the packs ask for, run after the
            plan's own in the adversarial pool.
        team: The agents, if any.
        notify: Told what the generator's agents' checks refused.

    Returns:
        The questions of each pool, by pool name.

    Raises:
        groundwork.core.errors.Invalid: An adversary is unknown, a
            families or questions file is invalid, the gold pool
            names no file, or the synthesis cannot be built.
    """
    seed = settings.evaluation.split.seed
    team = team or Crew()
    found: dict[str, list[values.Question]] = {}
    for name, pool in chosen.pools.items():
        if name == "synthetic":
            path = pathlib.Path(pool.families or settings.evaluation.questions)
            made = generator.Generator.load(
                path,
                paraphraser=team.paraphraser,
                dual=dual(settings, team, path),
            )
            batch = made.generate(seed, count(path))
            found[name] = list(batch.questions)
            if notify is not None:
                notify(batch)
        elif name == "adversarial":
            labels = tuple(dict.fromkeys((*pool.adversaries, *extra)))
            found[name] = attacks(labels, concepts, pool.count, seed)
        elif name == "gold":
            found[name] = gold(settings, pool.path)
    if "gold" not in chosen.pools and settings.evaluation.real:
        found["gold"] = gold(settings, None)
    return found


def attacks(
    labels: Sequence[str],
    concepts: Sequence[values.Concept],
    size: int,
    seed: int,
) -> list[values.Question]:
    """Has each named adversary write its attack questions.

    Args:
        labels: The adversaries' names, in order.
        concepts: The bundle's concepts they read.
        size: How many questions each writes.
        seed: The evaluation's seed.

    Returns:
        Every adversary's questions, in order.

    Raises:
        groundwork.core.errors.Invalid: An adversary is unknown.
    """
    found: list[values.Question] = []
    for label in labels:
        if label not in ADVERSARIES:
            raise errors.Invalid(f"no adversary is named {label!r}")
        found.extend(ADVERSARIES[label]().attack(concepts, size, seed))
    return found


def gold(settings: config.Config, path: str | None) -> list[values.Question]:
    """Reads people's verified questions for the gold pool.

    Args:
        settings: The configuration.
        path: The plan's gold file, or None to use evaluation.real.

    Returns:
        The questions, each with authority gold.

    Raises:
        groundwork.core.errors.Invalid: Neither names a file, or the
            file is not a valid questions file.
    """
    chosen = path or settings.evaluation.real
    if not chosen:
        raise errors.Invalid(
            "the gold pool needs pools.gold.path or evaluation.real"
        )
    return list(verified.load(pathlib.Path(chosen)))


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
        sensitivity=rules.sensitivity,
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
            deploy: service mode, no deploy block, no scheduler, a
            worker that is the server's account, or a setting the
            release refuses.
    """
    target = config.deployable(settings)
    if not target.scheduler:
        raise errors.Invalid("deploy.scheduler is not configured")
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
        mode=settings.access.mode,
        auth=auth(settings),
        scheduler=target.scheduler,
        bundle=folder,
        instances=target.instances,
        schedule=dict(settings.watch.schedule),
        first=first,
        number=target.number,
        groups=target.groups,
        worker=target.worker,
    )


def publisher(
    settings: config.Config, run: publish.Run | None = None
) -> publish.Publisher:
    """Builds the publisher that pushes watch's edits on a branch.

    Args:
        settings: The configuration.
        run: Runs one Git command and returns its output; by default
            a real subprocess.

    Returns:
        The publisher, pushing to watch.remote.

    Raises:
        groundwork.core.errors.Invalid: watch.remote is not set.
    """
    remote = settings.watch.remote
    if not remote:
        raise errors.Invalid("watch.remote is not configured")
    return publish.Publisher(run or publish.execute, remote)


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
