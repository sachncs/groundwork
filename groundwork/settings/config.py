# Copyright 2026 The Groundwork Authors. All rights reserved.
"""The configuration: groundwork.yaml, parsed and validated.

Every key is one word; nesting carries context. Each block is a frozen
model that rejects unknown keys, so a typo fails loudly instead of
being ignored. Durations are written as a count and a unit, such as
"300s", "24h" or "7d". load() reads a file into a Config and reports
every problem as groundwork.core.errors.Invalid; limits() and
deployable() hand the parts other chapters need.

Typical use:

    >>> duration("7d")
    datetime.timedelta(days=7)
    >>> config = Config.model_validate(
    ...     {"version": "0.5", "access": {"mode": "group",
    ...      "groups": {"analysts": "reader@example.com"}}})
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

from groundwork.core import errors
from groundwork.core import values

PATTERN = re.compile(r"^(\d+)([smhdw])$")
VARIABLE = re.compile(r"^[A-Z][A-Z0-9_]*$")
SECRET = re.compile(r"^projects/[^/\s]+/secrets/[^/\s]+(/versions/[^/\s]+)?$")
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


Duration = Annotated[datetime.timedelta, pydantic.BeforeValidator(duration)]
Reference = Annotated[str, pydantic.AfterValidator(reference)]
Digits = Annotated[
    str,
    pydantic.BeforeValidator(str),
    pydantic.StringConstraints(pattern=r"^[0-9]*$"),
]
Word = Annotated[str, pydantic.StringConstraints(pattern=r"^[a-z]+$")]


class Bundle(pydantic.BaseModel, extra="forbid", frozen=True):
    """Where the OKF bundle lives and how it is stamped.

    Attributes:
        path: The bundle folder.
        okf: The OKF version written as okf_version in concepts.
        producer: The producer named in generated events.
    """

    path: str = "./bundle"
    okf: str = "0.3"
    producer: str = "groundwork"


class Model(pydantic.BaseModel, extra="forbid", frozen=True):
    """One language model, named by provider.

    Attributes:
        provider: "gemini" or "claude" on Vertex, or another ADK
            provider when egress allows it.
        model: The model identifier.
    """

    provider: Word = "gemini"
    model: str = "gemini-x"


class Models(pydantic.BaseModel, extra="forbid", frozen=True):
    """The models that write text, and where prompts may go.

    Attributes:
        builder: Drafts concepts in build and evolve.
        agent: Answers questions in evaluation only.
        temperature: The sampling temperature for both.
        egress: "deny" keeps every prompt on Vertex-hosted models;
            "allow" permits other providers.
    """

    builder: Model = Model()
    agent: Model = Model()
    temperature: float = pydantic.Field(default=0.0, ge=0.0, le=2.0)
    egress: Literal["deny", "allow"] = "deny"

    @pydantic.model_validator(mode="after")
    def contain(self) -> Self:
        """Rejects providers outside Vertex when egress is denied.

        Returns:
            The models, unchanged.

        Raises:
            ValueError: A model's provider is neither gemini nor
                claude while egress is "deny".
        """
        if self.egress == "deny":
            for model in (self.builder, self.agent):
                if model.provider not in VERTEX:
                    raise ValueError(
                        f"provider {model.provider} is not on Vertex;"
                        " egress is deny"
                    )
        return self


class History(pydantic.BaseModel, extra="forbid", frozen=True):
    """Whether a BigQuery source reads query history.

    Attributes:
        enabled: True to read literal-stripped query history.
        days: How many days of history to read.
    """

    enabled: bool = False
    days: int = pydantic.Field(default=90, gt=0)


class Source(pydantic.BaseModel, extra="forbid", frozen=True):
    """One configured source. Each kind uses only its own keys.

    Attributes:
        name: The source's one-word name.
        kind: The plugin, such as "bigquery", "logs" or "storage".
        projects: BigQuery projects to survey.
        datasets: BigQuery datasets to survey.
        history: Query history settings for BigQuery.
        project: The project of a logs source.
        logs: Log names to survey.
        prefixes: Storage prefixes to survey.
        bucket: The storage bucket.
    """

    name: Word
    kind: Word
    projects: tuple[str, ...] = ()
    datasets: tuple[str, ...] = ()
    history: History = History()
    project: str | None = None
    logs: tuple[str, ...] = ()
    prefixes: tuple[str, ...] = ()
    bucket: str | None = None


class Document(pydantic.BaseModel, extra="forbid", frozen=True):
    """One collection of source documents, such as statements.

    Attributes:
        bucket: Where the documents live, such as "gs://acme/".
        prefer: "xbrl" to prefer filings, "pdf" to read pages.
        extractor: The extractor's name: "gemini", "documentai" or
            "bigquery".
        dataset: The BigQuery dataset facts are loaded into.
        processor: The Document AI Form Parser's resource name, for
            the documentai extractor.
        table: The object table over the bucket, for the bigquery
            extractor.
        connection: The BigQuery connection to the model, for the
            bigquery extractor.
    """

    bucket: str
    prefer: Literal["xbrl", "pdf"] = "xbrl"
    extractor: str = ""
    dataset: str = ""
    processor: str = ""
    table: str = ""
    connection: str = ""


class Trust(pydantic.BaseModel, extra="forbid", frozen=True):
    """How the server treats unverified concepts.

    Attributes:
        strict: True to serve only human-reviewed concepts.
    """

    strict: bool = False


class Limits(pydantic.BaseModel, extra="forbid", frozen=True):
    """The caps every data call obeys.

    Attributes:
        rows: Maximum rows returned to a caller.
        bytes: Maximum bytes a query may bill.
        window: Maximum time window for a log query.
        entries: Maximum log entries returned.
        size: Maximum bytes read from one object.
    """

    rows: int = pydantic.Field(default=100, gt=0)
    bytes: int = pydantic.Field(default=10 * 1024**3, gt=0)
    window: Duration = datetime.timedelta(hours=24)
    entries: int = pydantic.Field(default=500, gt=0)
    size: int = pydantic.Field(default=1024 * 1024, gt=0)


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


class Server(pydantic.BaseModel, extra="forbid", frozen=True):
    """The MCP server.

    Attributes:
        transport: The MCP transport, "streamable-http" or "stdio".
        expose: False serves meaning only, with no data tools.
        trust: How unverified concepts are treated.
        limits: The caps every data call obeys.
        url: The server's public base URL; the OAuth issuer.
        redirects: Client redirect URIs allowed besides loopback.
        secret: Names where the token signing key is kept.
        google: The server's Google OAuth client, by reference.
        vault: Where users' refresh tokens are kept.
        codes: The Firestore collection that spends each
            authorization code once.
    """

    transport: Literal["streamable-http", "stdio"] = "streamable-http"
    expose: bool = True
    trust: Trust = Trust()
    limits: Limits = Limits()
    url: str | None = None
    redirects: tuple[str, ...] = ()
    secret: Reference | None = None
    google: Google = Google()
    vault: Vault = Vault()
    codes: Word = "codes"


class Watch(pydantic.BaseModel, extra="forbid", frozen=True):
    """How the watcher keeps the bundle in step with its sources.

    Attributes:
        schedule: How often each source is reconciled, by source
            name, with "default" for the rest.
        lease: How long a concept stays fresh after reconcile.
        merge: "none" or "facts": what is merged without review.
        retention: How long reconcile reports are kept.
    """

    schedule: Mapping[str, str] = pydantic.Field(
        default_factory=lambda: {"default": "daily"}
    )
    lease: Duration = datetime.timedelta(days=7)
    merge: Literal["none", "facts"] = "none"
    retention: Duration = datetime.timedelta(days=30)


class Split(pydantic.BaseModel, extra="forbid", frozen=True):
    """How questions are divided between development and holdout.

    Attributes:
        holdout: The fraction of questions held out for the gate.
        seed: The seed of the division.
    """

    holdout: float = pydantic.Field(default=0.3, ge=0.0, le=1.0)
    seed: int = 7


class Budget(pydantic.BaseModel, extra="forbid", frozen=True):
    """The caps on an evaluation's data calls.

    Attributes:
        bytes: Maximum bytes one query may bill.
    """

    bytes: int = pydantic.Field(default=1024**3, gt=0)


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
        real: An optional file of real users' questions.
        split: How questions are divided.
        runs: Repetitions of each trial.
        arms: The arms compared.
        limits: The caps on data calls.
        endpoints: The MCP endpoint each arm's agent calls, by arm;
            the full arm defaults to the server's own.
        managed: The managed arm's data agent resource name.
        identities: The test identities, by the name questions use;
            "default" serves questions that name none.
    """

    plan: str = "questions/plan.yaml"
    questions: str = "questions/families.yaml"
    real: str | None = None
    split: Split = Split()
    runs: int = pydantic.Field(default=3, gt=0)
    arms: tuple[Word, ...] = ("full", "stripped", "managed")
    limits: Budget = Budget()
    endpoints: Mapping[Word, str] = pydantic.Field(default_factory=dict)
    managed: str | None = None
    identities: Mapping[Word, Identity] = pydantic.Field(default_factory=dict)


class Access(pydantic.BaseModel, extra="forbid", frozen=True):
    """Who data calls run as, and what callers may see.

    Attributes:
        mode: "user", "group" or "service" (development only).
        visibility: How concept visibility is decided, such as "iam".
        cache: How long a visibility decision is reused.
        sensitive: Columns whose values never enter the bundle.
        groups: The service account for each group, in group mode.
    """

    mode: Literal["user", "group", "service"] = "user"
    visibility: str = "iam"
    cache: Duration = datetime.timedelta(seconds=300)
    sensitive: tuple[str, ...] = ()
    groups: Mapping[str, str] = pydantic.Field(default_factory=dict)

    @pydantic.model_validator(mode="after")
    def complete(self) -> Self:
        """Requires at least one group account in group mode.

        Returns:
            The access block, unchanged.

        Raises:
            ValueError: The mode is "group" and no group is mapped.
        """
        if self.mode == "group" and not self.groups:
            raise ValueError("access.mode group needs access.groups")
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
    """

    holdout: bool = True
    access: bool = True
    refusal: Refusal = Refusal()


class Deploy(pydantic.BaseModel, extra="forbid", frozen=True):
    """Where and as whom the server is deployed.

    Attributes:
        target: The platform, such as "cloudrun".
        project: The Google Cloud project.
        region: The region.
        account: The server's service account email.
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

    target: Literal["cloudrun"] = "cloudrun"
    project: str
    region: str
    account: str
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

    version: str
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
