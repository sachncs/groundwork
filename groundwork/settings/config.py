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


Duration = Annotated[datetime.timedelta, pydantic.BeforeValidator(duration)]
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
        extractor: The extractor's name.
        dataset: The BigQuery dataset facts are loaded into.
    """

    bucket: str
    prefer: Literal["xbrl", "pdf"] = "xbrl"
    extractor: str = ""
    dataset: str = ""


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


class Server(pydantic.BaseModel, extra="forbid", frozen=True):
    """The MCP server.

    Attributes:
        transport: The MCP transport, "streamable-http" or "stdio".
        expose: False serves meaning only, with no data tools.
        trust: How unverified concepts are treated.
        limits: The caps every data call obeys.
    """

    transport: Literal["streamable-http", "stdio"] = "streamable-http"
    expose: bool = True
    trust: Trust = Trust()
    limits: Limits = Limits()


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
    """

    plan: str = "questions/plan.yaml"
    questions: str = "questions/families.yaml"
    real: str | None = None
    split: Split = Split()
    runs: int = pydantic.Field(default=3, gt=0)
    arms: tuple[Word, ...] = ("full", "stripped", "managed")
    limits: Budget = Budget()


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


class Gate(pydantic.BaseModel, extra="forbid", frozen=True):
    """What the deploy gate requires.

    Attributes:
        holdout: True to require the holdout evaluation to pass.
        access: True to require every authorization case to pass.
    """

    holdout: bool = True
    access: bool = True


class Deploy(pydantic.BaseModel, extra="forbid", frozen=True):
    """Where and as whom the server is deployed.

    Attributes:
        target: The platform, such as "cloudrun".
        project: The Google Cloud project.
        region: The region.
        account: The server's service account email.
        gate: What must pass before a deploy.
    """

    target: Literal["cloudrun"] = "cloudrun"
    project: str
    region: str
    account: str
    gate: Gate = Gate()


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
