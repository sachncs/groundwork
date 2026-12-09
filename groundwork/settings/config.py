# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The configuration: groundwork.yaml, parsed and validated.

Every key is one word; nesting carries context. Each block is a frozen
model that rejects unknown keys, so a typo fails loudly instead of
being ignored. Durations are written as a count and a unit, such as
"300s", "24h" or "7d". load() reads a file into a Config and reports
every problem as groundwork.core.errors.Invalid; limits() and
deployable() hand the parts other chapters need.

Every key is read by some command: tests/cli/keys.py walks this model
and fails when a field is referenced nowhere in the code.

Typical use:

    >>> duration("7d")
    datetime.timedelta(days=7)
    >>> config = Config.model_validate(
    ...     {"version": "0.5", "access": {"mode": "group",
    ...      "groups": {"analysts@example.com": "reader@example.com"}}})
    >>> limits(config).rows
    100
"""

import datetime
import os
import pathlib
import re
from collections.abc import Mapping
from typing import Annotated, Literal, Self

import pydantic
import yaml

from groundwork.build import model as models
from groundwork.core import errors
from groundwork.core import values

PATTERN = re.compile(r"^(\d+)([smhdw])$")
VARIABLE = re.compile(r"^[A-Z][A-Z0-9_]*$")
SECRET = re.compile(r"^projects/[^/\s]+/secrets/[^/\s]+(/versions/[^/\s]+)?$")
EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PART = r"[^\s@\"'\\]+"
PRINCIPAL = re.compile(rf"^(group|user):{PART}@{PART}\.{PART}$")
ARCHIVE = re.compile(r"^gs://[a-z0-9][a-z0-9._-]{1,220}[a-z0-9](/.*)?$")
UNITS = {
    "s": datetime.timedelta(seconds=1),
    "m": datetime.timedelta(minutes=1),
    "h": datetime.timedelta(hours=1),
    "d": datetime.timedelta(days=1),
    "w": datetime.timedelta(weeks=1),
}
VERTEX = frozenset({"gemini", "claude"})


def duration(text: object) -> datetime.timedelta:
    """Parses a duration such as "300s", "24h" or "7d".

    The units are s, m, h, d and w. A timedelta passes unchanged, so
    models can also be built in code.

    Args:
        text: The duration as written in the file.

    Returns:
        The duration.

    Raises:
        ValueError: The text is not a count followed by one unit.
    """
    if isinstance(text, datetime.timedelta):
        return text
    match = PATTERN.match(text) if isinstance(text, str) else None
    if match is None:
        raise ValueError(f"{text!r} is not a duration such as 24h or 7d")
    return int(match.group(1)) * UNITS[match.group(2)]


def reference(text: str) -> str:
    """Admits a reference to a secret, never the secret itself.

    A reference is the name of an environment variable, such as
    "GROUNDWORK_SECRET", or a Secret Manager resource, such as
    "projects/acme/secrets/signing" with an optional "/versions/3".

    Args:
        text: The reference as written in the file.

    Returns:
        The reference, unchanged.

    Raises:
        ValueError: The text is neither form, so it may be a value.
    """
    if VARIABLE.match(text) or SECRET.match(text):
        return text
    raise ValueError(
        "a secret is named by an environment variable or a Secret"
        " Manager resource, never written into the file"
    )


def principal(text: str) -> str:
    """Admits a BigQuery grantee: a group or a user, by email.

    Args:
        text: The grantee as written in the file, such as
            "group:auditors@example.com".

    Returns:
        The grantee, unchanged.

    Raises:
        ValueError: The text is not "group:" or "user:" and an email.
    """
    if PRINCIPAL.match(text):
        return text
    raise ValueError(f"{text!r} is not group:<email> or user:<email>")


Duration = Annotated[datetime.timedelta, pydantic.BeforeValidator(duration)]
Reference = Annotated[str, pydantic.AfterValidator(reference)]
Grantee = Annotated[str, pydantic.AfterValidator(principal)]
Digits = Annotated[
    str,
    pydantic.BeforeValidator(str),
    pydantic.StringConstraints(pattern=r"^[0-9]*$"),
]
Word = Annotated[str, pydantic.StringConstraints(pattern=r"^[a-z]+$")]
Prefix = Annotated[str, pydantic.StringConstraints(pattern=ARCHIVE.pattern)]
Remote = Annotated[str, pydantic.StringConstraints(pattern=r"^[^-\s]\S*$")]


class Bundle(pydantic.BaseModel, extra="forbid", frozen=True):
    """Where the OKF bundle lives and how it is stamped.

    Attributes:
        path: The bundle folder.
        producer: The producer named in generated events.
    """

    path: str = "./bundle"
    producer: str = "groundwork"


class Model(pydantic.BaseModel, extra="forbid", frozen=True):
    """One language model, named by provider.

    Attributes:
        provider: "gemini" or "claude" on Vertex, or another ADK
            provider when egress allows it.
        model: The model identifier.
        endpoint: The URL a litellm model is served at, such as
            "http://localhost:11434"; litellm's own default if unset.
        thinking: False to ask an Ollama model to answer without
            thinking first; None leaves the model's default.
        window: The context window, in tokens, an Ollama model is
            loaded with; None leaves Ollama's default.
        reply: The most tokens one reply may hold, so a runaway
            generation stops; None leaves the provider's default.
        deadline: The most time one call may take before it fails;
            None waits as long as the provider does.
    """

    provider: Word = "gemini"
    model: str = "gemini-x"
    endpoint: str | None = None
    thinking: bool | None = None
    window: int | None = pydantic.Field(default=None, gt=0)
    reply: int | None = pydantic.Field(default=None, gt=0)
    deadline: Duration | None = pydantic.Field(
        default=None, gt=datetime.timedelta(0)
    )

    @pydantic.model_validator(mode="after")
    def switched(self) -> Self:
        """Allows thinking and window only on an Ollama model.

        Returns:
            The model, unchanged.

        Raises:
            ValueError: thinking or window is set for a model that
                is not a litellm Ollama model.
        """
        tuned = self.thinking is not None or self.window is not None
        if tuned and not models.ollama(self.provider, self.model):
            raise ValueError(
                "thinking and window are set only for an Ollama model,"
                f" not {self.model}"
            )
        return self

    def local(self) -> bool:
        """Reports whether the model is served on this machine.

        Returns:
            True for a litellm Ollama model at a loopback endpoint or
            none, as groundwork.build.model.local rules.
        """
        return models.local(self.provider, self.model, self.endpoint)


class Models(pydantic.BaseModel, extra="forbid", frozen=True):
    """The models that write text, and where prompts may go.

    The evaluation's agent roles write words only; code checks
    every reply before it becomes a question, gold or a note, and
    none of them ever gates.

    Attributes:
        builder: Drafts concepts in build and evolve.
        agent: Answers questions in evaluation only.
        paraphraser: Rewords generated questions, if set.
        synthesizer: Drafts the dual families' questions from a
            surveyed schema, if set; it needs two solvers.
        solvers: The two models that each write SQL for a drafted
            question, which must differ; none, or exactly two.
        triage: Explains evolve's failures for people, if set.
        temperature: The sampling temperature for all of them.
        egress: "deny" keeps every prompt on Vertex-hosted models
            or a model served on this machine; "allow" permits other
            providers.
    """

    builder: Model = Model()
    agent: Model = Model()
    paraphraser: Model | None = None
    synthesizer: Model | None = None
    solvers: tuple[Model, ...] = ()
    triage: Model | None = None
    temperature: float = pydantic.Field(default=0.0, ge=0.0, le=2.0)
    egress: Literal["deny", "allow"] = "deny"

    @pydantic.model_validator(mode="after")
    def contain(self) -> Self:
        """Rejects models outside Vertex when egress is denied.

        A model served on this machine is not egress: see
        Model.local.

        Returns:
            The models, unchanged.

        Raises:
            ValueError: A model's provider is neither gemini nor
                claude, and the model is not local, while egress is
                "deny".
        """
        if self.egress == "deny":
            roles = (self.paraphraser, self.synthesizer, self.triage)
            for model in (self.builder, self.agent, *self.solvers, *roles):
                if (
                    model is not None
                    and model.provider not in VERTEX
                    and not model.local()
                ):
                    raise ValueError(
                        f"provider {model.provider} is neither on Vertex"
                        " nor local; egress is deny"
                    )
        return self

    @pydantic.model_validator(mode="after")
    def independent(self) -> Self:
        """Requires two solvers on different models for synthesis.

        Returns:
            The models, unchanged.

        Raises:
            ValueError: There are solvers but not two, they share a
                model, or a synthesizer is set without them.
        """
        if self.solvers and len(self.solvers) != 2:
            raise ValueError("models.solvers names exactly two models")
        if len({model.model for model in self.solvers}) == 1:
            raise ValueError("models.solvers must be two different models")
        if self.synthesizer is not None and not self.solvers:
            raise ValueError("models.synthesizer needs models.solvers")
        return self


class History(pydantic.BaseModel, extra="forbid", frozen=True):
    """Where a source's query history comes from.

    Attributes:
        enabled: True to read a BigQuery source's literal-stripped
            query history, whose recurring shapes a model drafts as
            metrics.
        days: How many days of that history to read.
        path: A file of past questions with their SQL, one JSON
            object per line, mined for definitions with no model
            when discover lists history.
        database: The database whose lines of that file are read;
            by default, for a sqlite source, its file's name without
            the suffix. Lines that name no database are always read.
    """

    enabled: bool = False
    days: int = pydantic.Field(default=90, gt=0)
    path: str | None = None
    database: str | None = None


class Source(pydantic.BaseModel, extra="forbid", frozen=True):
    """One configured source. Each kind uses only its own keys.

    Attributes:
        name: The source's one-word name.
        kind: The plugin: "bigquery", "logs", "storage", "xbrl" or
            "sqlite".
        projects: BigQuery projects to survey.
        datasets: BigQuery datasets to survey.
        history: Where query history comes from.
        discover: The steps that discover definitions with no model:
            "history" mines past questions from history.path, and
            "dictionary" proposes them from the data dictionary,
            value profiles and keys. Each is switched alone.
        sketch: True to record, at build, a sketch of every column's
            values in each table's concept, so watch can tell when a
            column keeps its name but changes what it holds.
        samples: True to record, at build, up to 200
            distinct short values of each non-sensitive text column
            in each table's concept, so the server finds the column
            a question's value names; False keeps data values out of
            the bundle. Restricted tables are never sampled.
        project: The project of a logs source.
        logs: Log names to survey.
        prefixes: Storage prefixes to survey.
        bucket: The storage bucket.
        entities: The reporting entities an xbrl source binds, such
            as ten-digit CIKs.
        elements: The XBRL element each canonical line maps to, for
            an xbrl source, such as {"pat": "us-gaap:ProfitLoss"}.
        url: The companyfacts URL template of an xbrl source, with
            an "{entity}" placeholder; by default the SEC's.
        agent: Names where the User-Agent contact of an xbrl source
            is kept, by reference only.
        path: The database file of a sqlite source.
    """

    name: Word
    kind: Word
    projects: tuple[str, ...] = ()
    datasets: tuple[str, ...] = ()
    history: History = History()
    discover: tuple[Literal["history", "dictionary"], ...] = ()
    sketch: bool = False
    samples: bool = True
    project: str | None = None
    logs: tuple[str, ...] = ()
    prefixes: tuple[str, ...] = ()
    bucket: str | None = None
    entities: tuple[str, ...] = ()
    elements: Mapping[Word, str] = pydantic.Field(default_factory=dict)
    url: str | None = None
    agent: Reference | None = None
    path: str | None = None

    @pydantic.model_validator(mode="after")
    def mined(self) -> Self:
        """Requires a history file for mining past questions.

        Returns:
            The source, unchanged.

        Raises:
            ValueError: discover lists history but history.path is
                not set.
        """
        if "history" in self.discover and not self.history.path:
            raise ValueError(
                f"source {self.name}: discover history needs history.path"
            )
        return self


class Document(pydantic.BaseModel, extra="forbid", frozen=True):
    """One collection of source documents, such as statements.

    Each PDF lies in a folder named for its reporting entity, directly
    under the bucket path: gs://acme/statements/<entity>/<file>.pdf.

    Attributes:
        bucket: Where the documents live, such as "gs://acme/".
        extractor: The extractor's name: "gemini", "documentai" or
            "bigquery".
        project: The project the ledger dataset lives in and its
            queries bill; by default the client's own.
        processor: The Document AI Form Parser's resource name, for
            the documentai extractor.
        table: The object table over the bucket, for the bigquery
            extractor.
        connection: The BigQuery connection to the model, for the
            bigquery extractor.
        ocr: The Document AI Enterprise OCR processor's resource
            name, which reads pages that have no text layer.
        xbrl: The xbrl source whose filed facts each document's
            figures are compared with (check V7).
        basis: The basis the documents report on.
        currency: The ISO currency code the documents report in.
        readers: The principals who hold each role a pack's row
            access policies grant, by role; each is "group:" or
            "user:" and an email.
    """

    bucket: str
    extractor: str = ""
    project: str | None = None
    processor: str = ""
    table: str = ""
    connection: str = ""
    ocr: str = ""
    xbrl: Word | None = None
    basis: Literal["standalone", "consolidated"] = "standalone"
    currency: str = ""
    readers: Mapping[Word, tuple[Grantee, ...]] = pydantic.Field(
        default_factory=dict
    )


class Limits(pydantic.BaseModel, extra="forbid", frozen=True):
    """The caps every data call obeys.

    Attributes:
        rows: Maximum rows returned to a caller.
        bytes: Maximum bytes a query may bill.
        window: Maximum time window for a log query.
        entries: Maximum log entries returned.
        size: Maximum bytes read from one object.
        budget: Maximum bytes one caller's BigQuery queries may bill
            in one UTC day, all together; 0 sets no daily limit.
    """

    rows: int = pydantic.Field(default=100, gt=0)
    bytes: int = pydantic.Field(default=10 * 1024**3, gt=0)
    window: Duration = datetime.timedelta(hours=24)
    entries: int = pydantic.Field(default=500, gt=0)
    size: int = pydantic.Field(default=1024 * 1024, gt=0)
    budget: int = pydantic.Field(default=100 * 1024**3, ge=0)


class Google(pydantic.BaseModel, extra="forbid", frozen=True):
    """The server's own Google OAuth client, by reference only.

    Attributes:
        client: Names where the OAuth client ID is kept.
        secret: Names where the OAuth client secret is kept.
    """

    client: Reference | None = None
    secret: Reference | None = None


class Vault(pydantic.BaseModel, extra="forbid", frozen=True):
    """Where users' Google refresh tokens are kept, in user mode.

    Attributes:
        collection: The Firestore collection holding sealed tokens.
        key: The Cloud KMS key that seals them, as a resource name.
    """

    collection: Word = "tokens"
    key: str | None = None


class Development(pydantic.BaseModel, extra="forbid", frozen=True):
    """The one caller every request speaks for, in service mode.

    Attributes:
        principal: The account email every request runs as.
        enabled: True to accept requests at all; off by default, so
            a development server refuses every caller until asked.
    """

    principal: str | None = None
    enabled: bool = False


class Server(pydantic.BaseModel, extra="forbid", frozen=True):
    """The MCP server.

    Attributes:
        transport: The MCP transport; only "streamable-http" carries
            the headers every call is authorized by.
        expose: False serves meaning only, with no data tools.
        limits: The caps every data call obeys.
        url: The server's public base URL; the OAuth issuer.
        redirects: Client redirect URIs allowed besides loopback.
        secret: Names where the token signing key is kept.
        google: The server's Google OAuth client, by reference.
        vault: Where users' refresh tokens are kept.
        codes: The Firestore collection that spends each
            authorization code once.
        spending: The Firestore collection that counts each caller's
            billed BigQuery bytes by day, when deployed.
        development: The caller of every request, in service mode.
    """

    transport: Literal["streamable-http"] = "streamable-http"
    expose: bool = True
    limits: Limits = Limits()
    url: str | None = None
    redirects: tuple[str, ...] = ()
    secret: Reference | None = None
    google: Google = Google()
    vault: Vault = Vault()
    codes: Word = "codes"
    spending: Word = "spending"
    development: Development = Development()


class Watch(pydantic.BaseModel, extra="forbid", frozen=True):
    """How the watcher keeps the bundle in step with its sources.

    Attributes:
        schedule: How often each source is reconciled, by source
            name, with "default" for the rest.
        remote: The Git remote of the bundle's own repository. When
            set, watch clones it, reconciles the clone and pushes the
            edits on a dated branch; when not, edits stay local.
    """

    schedule: Mapping[str, str] = pydantic.Field(
        default_factory=lambda: {"default": "daily"}
    )
    remote: Remote | None = None


class Split(pydantic.BaseModel, extra="forbid", frozen=True):
    """How an evaluation's random draws are seeded.

    Attributes:
        seed: The seed of generated questions, adversaries and the
            statistics.
    """

    seed: int = 7


class Identity(pydantic.BaseModel, extra="forbid", frozen=True):
    """A test identity that evaluation questions run as.

    Attributes:
        name: The account email the identity acts as.
        groups: The groups it belongs to.
    """

    name: str
    groups: tuple[str, ...] = ()


class Evaluation(pydantic.BaseModel, extra="forbid", frozen=True):
    """How the harness evaluates the bundle.

    Attributes:
        plan: The evaluation plan file.
        questions: The question families file.
        real: The file of people's verified questions, read as the
            gold pool when the plan's gold pool names no path.
        split: How the evaluation is seeded.
        endpoints: The MCP endpoint each arm's agent calls, by arm;
            the full arm defaults to the server's own.
        managed: The managed arm's data agent resource name.
        identities: The test identities, by the name questions use;
            "default" serves questions that name none.
        mutations: True to run the mutation self-test after the
            trials, so the evidence carries the harness's
            sensitivity.
        archive: The gs:// prefix each run folder is copied under.
        audits: The YAML file of the audits people recorded for the
            families whose gold is dual.
    """

    plan: str = "questions/plan.yaml"
    questions: str = "questions/families.yaml"
    real: str | None = None
    split: Split = Split()
    endpoints: Mapping[Word, str] = pydantic.Field(default_factory=dict)
    managed: str | None = None
    identities: Mapping[Word, Identity] = pydantic.Field(default_factory=dict)
    mutations: bool = False
    archive: Prefix | None = None
    audits: str | None = None


class Access(pydantic.BaseModel, extra="forbid", frozen=True):
    """Who data calls run as, and what callers may see.

    Attributes:
        mode: "user", "group" or "service" (development only).
        cache: How long a visibility decision is reused.
        groups: The service account for each group, by the group's
            email, in group mode.
    """

    mode: Literal["user", "group", "service"] = "user"
    cache: Duration = datetime.timedelta(seconds=300)
    groups: Mapping[str, str] = pydantic.Field(default_factory=dict)

    @pydantic.model_validator(mode="after")
    def complete(self) -> Self:
        """Requires group accounts in group mode, keyed by email.

        Returns:
            The access block, unchanged.

        Raises:
            ValueError: The mode is "group" and no group is mapped,
                or a group is not named by its email.
        """
        if self.mode == "group" and not self.groups:
            raise ValueError("access.mode group needs access.groups")
        for name in self.groups:
            if not EMAIL.match(name):
                raise ValueError(f"access.groups: {name!r} is not an email")
        return self


class Refusal(pydantic.BaseModel, extra="forbid", frozen=True):
    """How well the product must decline, on holdout.

    Attributes:
        accuracy: The least share of unanswerable questions the
            product must decline.
        wrong: The most share of answerable questions it may decline.
    """

    accuracy: float = pydantic.Field(default=0.9, ge=0.0, le=1.0)
    wrong: float = pydantic.Field(default=0.05, ge=0.0, le=1.0)


class Gate(pydantic.BaseModel, extra="forbid", frozen=True):
    """What the deploy gate requires.

    Attributes:
        holdout: True to require the holdout evaluation to pass.
        access: True to require every authorization case to pass.
        refusal: The abstention thresholds on holdout.
        sensitivity: The least share of mutations the harness must
            catch, when the evidence measured it.
    """

    holdout: bool = True
    access: bool = True
    refusal: Refusal = Refusal()
    sensitivity: float = pydantic.Field(default=0.8, ge=0.0, le=1.0)


class Deploy(pydantic.BaseModel, extra="forbid", frozen=True):
    """Where and as whom the server is deployed.

    Attributes:
        project: The Google Cloud project.
        region: The region.
        account: The server's service account email. It holds no
            data roles: the server reads data only as each caller.
        worker: The job's service account email, which must differ
            from account; the job's data roles are granted to it.
        gate: What must pass before a deploy.
        scheduler: The account Cloud Scheduler runs the job as.
        number: The project number, which IAP's service agent needs.
        instances: The most instances the service may scale to.
        groups: The group emails granted access in group mode.
        service: The Cloud Run service's name.
        job: The Cloud Run job's name.
        image: The untagged image repository; by default the
            "groundwork" repository in the region's Artifact Registry.
        auth: How callers are authenticated: "oauth" in user mode,
            "iap" or "invoker" in group mode; by default oauth, or
            iap when the project number is given.
    """

    project: str
    region: str
    account: str
    worker: str
    gate: Gate = Gate()
    scheduler: str | None = None
    number: Digits = ""
    instances: int = pydantic.Field(default=10, gt=0)
    groups: tuple[str, ...] = ()
    service: str = "groundwork"
    job: str = "groundwork-job"
    image: str | None = None
    auth: Literal["oauth", "iap", "invoker"] | None = None


class Config(pydantic.BaseModel, extra="forbid", frozen=True):
    """The whole of groundwork.yaml.

    Attributes:
        version: The configuration format version.
        bundle: Where the bundle lives.
        models: The models that write text.
        sources: The sources to survey, in order.
        packs: The domain packs to load.
        documents: Document collections, by one-word name.
        server: The MCP server.
        watch: How the watcher runs.
        evaluation: How the harness evaluates.
        access: Who data calls run as.
        deploy: Where the server is deployed, if anywhere.
    """

    version: Literal["0.5"]
    bundle: Bundle = Bundle()
    models: Models = Models()
    sources: tuple[Source, ...] = ()
    packs: tuple[Word, ...] = ()
    documents: Mapping[Word, Document] = pydantic.Field(default_factory=dict)
    server: Server = Server()
    watch: Watch = Watch()
    evaluation: Evaluation = Evaluation()
    access: Access = Access()
    deploy: Deploy | None = None

    @pydantic.model_validator(mode="after")
    def distinct(self) -> Self:
        """Requires every source name to be unique.

        Returns:
            The configuration, unchanged.

        Raises:
            ValueError: Two sources share a name.
        """
        names = [source.name for source in self.sources]
        for name in names:
            if names.count(name) > 1:
                raise ValueError(f"source {name} is configured twice")
        return self

    @pydantic.model_validator(mode="after")
    def linked(self) -> Self:
        """Requires each collection's xbrl key to name an xbrl source.

        Returns:
            The configuration, unchanged.

        Raises:
            ValueError: A collection names a source that is missing
                or is not of kind xbrl.
        """
        kinds = {source.name: source.kind for source in self.sources}
        for name, entry in self.documents.items():
            if entry.xbrl is not None and kinds.get(entry.xbrl) != "xbrl":
                raise ValueError(
                    f"documents.{name}.xbrl: {entry.xbrl} is not an"
                    " xbrl source"
                )
        return self

    @pydantic.model_validator(mode="after")
    def contained(self) -> Self:
        """Keeps development callers to service mode.

        Returns:
            The configuration, unchanged.

        Raises:
            ValueError: server.development is enabled while the
                access mode is not "service".
        """
        if self.server.development.enabled and self.access.mode != "service":
            raise ValueError(
                "server.development is for access.mode service only"
            )
        return self


def load(path: str | os.PathLike[str]) -> Config:
    """Reads and validates a configuration file.

    Args:
        path: The groundwork.yaml file.

    Returns:
        The validated configuration.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read, is
            not YAML, is not a mapping, or fails validation.
    """
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8")
        document = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise errors.Invalid(f"{path}: {e}") from e
    if not isinstance(document, dict):
        raise errors.Invalid(f"{path}: the configuration is not a mapping")
    try:
        return Config.model_validate(document)
    except pydantic.ValidationError as e:
        raise errors.Invalid(f"{path}: {e}") from e


def limits(config: Config) -> values.Limits:
    """Gives the caps every data call obeys, as a core value.

    Args:
        config: The configuration.

    Returns:
        The server's limits.
    """
    caps = config.server.limits
    return values.Limits(
        rows=caps.rows,
        bytes=caps.bytes,
        window=caps.window,
        entries=caps.entries,
        size=caps.size,
        budget=caps.budget,
    )


def deployable(config: Config) -> Deploy:
    """Checks that a configuration may be deployed.

    Service mode serves every caller as one account, so it is for
    development and evaluation only and is never deployed.

    Args:
        config: The configuration.

    Returns:
        The deploy block.

    Raises:
        groundwork.core.errors.Invalid: The access mode is "service",
            or the configuration has no deploy block.
    """
    if config.access.mode == "service":
        raise errors.Invalid("deploy refuses access.mode service")
    if config.deploy is None:
        raise errors.Invalid("the configuration has no deploy block")
    return config.deploy
