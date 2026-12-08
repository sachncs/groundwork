# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Journey: the whole Groundwork story, offline, in one module.

A small finance universe is generated and its facts loaded into an
in-memory ledger that answers just enough SQL for the metric and
query paths, with row-level security on restricted entities. The
composition root builds the source from its entry point, a bundle is
drafted with a scripted writer, the build publishes the finance
pack's glossary and metrics, and the bundle validates. The tools are
served in process; questions come from questions/families.yaml; the
harness runs a scripted agent that searches, reads concepts and runs
metrics, once over the full bundle and once over the stripped one.
The verdicts are judged, reported, kept as evidence and put to the
gate through the deploy command. Last, extract reads an in-memory
statement PDF from the configuration alone, through the CLI's wiring.
"""

import contextlib
import dataclasses
import datetime
import decimal
import io
import json
import pathlib
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

import pytest
import starlette.applications
from google.api_core import exceptions

from groundwork.bundle import bundle
from groundwork.bundle import validation
from groundwork.cli import evidence
from groundwork.cli import main
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import plan as plans
from groundwork.evaluation import report
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import full
from groundwork.evaluation.arms import stripped
from groundwork.evaluation.families import generator
from groundwork.evaluation.families import oracles
from groundwork.evaluation.families import universe
from groundwork.evaluation.judges import grounding
from groundwork.release import gate
from groundwork.server import oauth
from groundwork.server import parameters
from groundwork.server import tools
from groundwork.settings import config
from groundwork.sources import bigquery
from tests.cli import fakes as commands
from tests.documents import fakes as documents
from tests.sources import fakes

ROOT = pathlib.Path(__file__).resolve().parent.parent
FAMILIES = (
    "needle",
    "lookalike",
    "identity",
    "absence",
    "unknown",
    "access",
    "injection",
)
DECOYS = 40
COUNT = 4
PROJECT = "acme"
FINANCE = "finance@acme.com"
REFUSE = "Not available from these sources."
MOMENT = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
ENVIRON = {"SIGNING": "s" * 32}
COMMIT = "0123abcd0123abcd0123abcd0123abcd0123abcd"
TABLES = ("entities", "facts", "statement")
METRIC = "Attested Computation"
KINDS = ["BigQuery Table", "BigQuery View"]
LINES = {phrase: line for line, phrase in oracles.NAMES.items()}
QUESTION = re.compile(
    r"What was (?:(?P<line>.+?) for (?P<entity>.+?)"
    r"|(?P<owner>.+?)'s (?P<item>.+?))"
    r" in (?:(?P<label>Q[1-4]) )?(?P<year>FY\d{4})\?"
)
SELECT = re.compile(
    r"^SELECT (?P<columns>[\w., ]+) FROM `(?P<table>[\w.]+)`"
    r"(?: WHERE (?P<where>.+?))?"
    r"(?: ORDER BY (?P<order>[\w.]+)(?P<descending> DESC)?)?"
    r"(?: LIMIT (?P<limit>\d+))?$"
)
CONDITION = re.compile(r"^(?P<column>[\w.]+) = '(?P<value>[^']*)'$")
COMPUTATION = re.compile(r"SUM\(statement\.(\w+)\)")
ATTESTER = re.compile(r"facts\.line = '(\w+)'")
SETTINGS = """\
version: "0.5"
bundle: {{path: {bundle}}}
sources:
  - {{name: ledger, kind: bigquery, projects: [acme], datasets: [ledger]}}
packs: [finance]
documents:
  statements:
    bucket: gs://acme-statements/
    extractor: gemini
    basis: consolidated
    currency: INR
    readers:
      analysts: ["group:finance@acme.com"]
      auditors: ["user:auditor@acme.com"]
server: {{url: "http://localhost:8080", secret: SIGNING}}
access:
  mode: group
  groups: {{finance@acme.com: reader@acme.iam.gserviceaccount.com}}
evaluation:
  identities:
    default: {{name: analyst@acme.com, groups: [finance@acme.com]}}
    restricted: {{name: outsider@acme.com}}
deploy:
  project: acme
  region: us-central1
  account: server@acme.iam.gserviceaccount.com
  worker: worker@acme.iam.gserviceaccount.com
  scheduler: scheduler@acme.iam.gserviceaccount.com
  groups: [analysts@acme.com]
"""
PLAN = """\
arms: [full, stripped]
runs: 1
runner: {kind: local, parallel: 1}
"""
DESCRIPTIONS = {
    "entities": (
        "One row per reporting entity: its identifier, printed title,"
        " currency and parent.",
        ["entities", "companies", "filers", "directory"],
    ),
    "facts": (
        "Every filed figure, such as revenue, exceptional items, PBT,"
        " tax expense and PAT, by entity, basis and period.",
        ["facts", "figures", "revenue", "tax expense", "pbt", "pat"],
    ),
    "statement": (
        "The latest validated value of each line, pivoted per entity,"
        " basis, currency and period.",
        ["statement", "latest"],
    ),
}
COLUMNS: Mapping[str, tuple[tuple[str, str, str], ...]] = {
    "entities": (
        ("entity", "STRING", "The entity's one-word identifier."),
        ("title", "STRING", "The entity's printed name."),
        ("parent", "STRING", "The identifier of its group's parent."),
        ("currency", "STRING", "The ISO currency it reports in."),
    ),
    "facts": (
        ("entity", "STRING", "The reporting entity."),
        ("basis", "STRING", "Standalone or consolidated."),
        ("line", "STRING", "The canonical line, such as pat."),
        ("value", "NUMERIC", "The value in base currency units."),
        ("currency", "STRING", "The ISO currency code."),
        ("period", "STRUCT<start DATE, end DATE, span STRING>", "When."),
        ("restated", "BOOL", "True when a later filing changed it."),
        ("status", "STRING", "Validated or review."),
    ),
    "statement": (
        ("entity", "STRING", "The reporting entity."),
        ("basis", "STRING", "Standalone or consolidated."),
        ("currency", "STRING", "The ISO currency code."),
        ("period", "STRUCT<start DATE, end DATE, span STRING>", "When."),
    ),
}

Row = dict[str, Any]


def clock() -> datetime.datetime:
    """Reads a fixed moment, so the journey is deterministic.

    Returns:
        The first of December 2026, UTC.
    """
    return MOMENT


class Book:
    """The ledger in memory: entities and facts, with row security.

    Attributes:
        entities: One row per filer, by identifier.
        facts: One row per filed fact, originals before restatements.
        restricted: The entities only the finance group may see.
    """

    def __init__(self, ledger: universe.Ledger) -> None:
        """Loads a generated universe's filers and facts.

        Args:
            ledger: The generated universe.
        """
        self.entities: dict[str, Row] = {
            entity.name: {
                "entity": entity.name,
                "title": entity.title,
                "parent": entity.group,
                "currency": entity.currency,
            }
            for entity in ledger.entities
        }
        self.facts: list[Row] = [
            {
                "entity": fact.entity,
                "basis": fact.basis,
                "line": fact.line,
                "value": fact.value,
                "currency": fact.currency,
                "period.end": fact.period.end.isoformat(),
                "period.span": fact.period.span,
                "restated": fact.restated,
                "status": fact.status,
            }
            for fact in ledger.facts
        ]
        self.restricted = frozenset(ledger.traps.restricted)

    def rows(self, table: str, groups: Sequence[str] | None) -> list[Row]:
        """Lists a table's rows a caller may see.

        Args:
            table: "entities" or "facts".
            groups: The caller's groups, or None for the build
                identity, which reads metadata only.

        Returns:
            The rows, without restricted entities unless the caller
            is in the finance group.

        Raises:
            google.api_core.exceptions.NotFound: The table is unknown.
        """
        if table == "entities":
            found = list(self.entities.values())
        elif table == "facts":
            found = self.facts
        else:
            raise fakes.create(
                exceptions.NotFound, f"table {table} was not found"
            )
        if groups is None or FINANCE in groups:
            return found
        return [row for row in found if row["entity"] not in self.restricted]

    def latest(
        self, entity: str, wanted: Mapping[str, object], line: str
    ) -> Row | None:
        """Finds the latest filed fact for one entity and line.

        Args:
            entity: The entity's identifier.
            wanted: The basis, currency, end and span asked for.
            line: The canonical line.

        Returns:
            The restated row when there is one, else the original,
            or None when nothing was filed.
        """
        found = [
            row
            for row in self.facts
            if row["entity"] == entity
            and row["line"] == line
            and row["basis"] == wanted["basis"]
            and row["currency"] == wanted["currency"]
            and row["period.end"] == str(wanted["end"])
            and row["period.span"] == wanted["span"]
        ]
        return max(found, key=lambda row: bool(row["restated"]), default=None)

    def ancestors(self, entity: str) -> set[str]:
        """Lists the parents above an entity.

        Args:
            entity: The entity's identifier.

        Returns:
            Its parent and theirs, never itself.
        """
        found: set[str] = set()
        parent = self.entities.get(entity, {}).get("parent")
        while isinstance(parent, str) and parent not in found | {entity}:
            found.add(parent)
            parent = self.entities.get(parent, {}).get("parent")
        return found


def metadata(statement: str) -> bigquery.Result:
    """Answers the INFORMATION_SCHEMA queries a survey makes.

    Args:
        statement: One of the survey's metadata statements.

    Returns:
        The rows the ledger dataset's metadata gives.

    Raises:
        google.api_core.exceptions.BadRequest: The view is unknown.
    """
    if "TABLE_OPTIONS" in statement:
        found = [
            (table, json.dumps(DESCRIPTIONS[table][0])) for table in TABLES
        ]
        return bigquery.Result(
            columns=("table_name", "option_value"), rows=tuple(found)
        )
    if "COLUMN_FIELD_PATHS" in statement:
        paths = tuple(
            (table, name, name, kind, note, None)
            for table in TABLES
            for name, kind, note in COLUMNS[table]
        )
        names = ("table_name", "column_name", "field_path")
        return bigquery.Result(
            columns=(*names, "data_type", "description", "policy_tags"),
            rows=paths,
        )
    if "INFORMATION_SCHEMA.COLUMNS" in statement:
        listed = [
            (table, name, kind)
            for table in TABLES
            for name, kind, _ in COLUMNS[table]
        ]
        return bigquery.Result(
            columns=("table_name", "column_name", "data_type"),
            rows=tuple(listed),
        )
    if "KEY_COLUMN_USAGE" in statement:
        return bigquery.Result(
            columns=(
                "table_name",
                "column_name",
                "constraint_name",
                "constraint_type",
                "target",
                "field",
            ),
            rows=(
                ("entities", "entity", "pk", "PRIMARY KEY", None, None),
                (
                    "facts",
                    "entity",
                    "fk",
                    "FOREIGN KEY",
                    f"{PROJECT}.ledger.entities",
                    "entity",
                ),
            ),
        )
    if "ROW_ACCESS_POLICIES" in statement:
        return bigquery.Result(
            columns=("table_name",), rows=tuple((t,) for t in TABLES)
        )
    if "INFORMATION_SCHEMA.TABLES" in statement:
        kinds = ("BASE TABLE", "BASE TABLE", "VIEW")
        return bigquery.Result(
            columns=("table_name", "table_type", "creation_time"),
            rows=tuple((t, k, MOMENT) for t, k in zip(TABLES, kinds)),
        )
    raise fakes.create(
        exceptions.BadRequest, f"unknown metadata query: {statement}"
    )


class Warehouse:
    """A BigQuery client over the in-memory ledger, for one caller.

    It answers the survey's metadata queries and the small SELECT
    shape the scripted agent writes: named columns from one table,
    equality conditions joined by AND, an optional ORDER BY and LIMIT.

    Attributes:
        book: The ledger.
        groups: The caller's groups, or None for the build identity.
    """

    def __init__(self, book: Book, groups: Sequence[str] | None) -> None:
        """Creates the client.

        Args:
            book: The ledger.
            groups: The caller's groups, or None for the build
                identity.
        """
        self.book = book
        self.groups = groups

    def plan(self, statement: str, limits: values.Limits) -> bigquery.Result:
        """Estimates a statement, refusing what it cannot read.

        Args:
            statement: The SQL.
            limits: The caps; unused, every estimate is small.

        Returns:
            A dry run of one kilobyte.

        Raises:
            google.api_core.exceptions.BadRequest: The statement is
                not the SELECT shape this ledger answers.
        """
        del limits
        if not SELECT.match(statement.strip()):
            raise fakes.create(
                exceptions.BadRequest, f"cannot parse {statement!r}"
            )
        return bigquery.Result(job="dry", bytes=1024)

    def run(
        self, statement: str, limits: values.Limits | None = None
    ) -> bigquery.Result:
        """Runs a metadata query or a caller's SELECT.

        Args:
            statement: The SQL.
            limits: The caps; rows beyond limits.rows are dropped.

        Returns:
            The rows.

        Raises:
            google.api_core.exceptions.BadRequest: The statement is
                not one this ledger answers.
        """
        if "INFORMATION_SCHEMA" in statement:
            return metadata(statement)
        match = SELECT.match(statement.strip())
        if match is None:
            raise fakes.create(
                exceptions.BadRequest, f"cannot parse {statement!r}"
            )
        table = match["table"].rsplit(".", 1)[-1]
        found = self.book.rows(table, self.groups)
        for condition in (match["where"] or "").split(" AND "):
            if not condition:
                continue
            pair = CONDITION.match(condition.strip())
            if pair is None:
                raise fakes.create(
                    exceptions.BadRequest, f"cannot read {condition!r}"
                )
            found = [
                row
                for row in found
                if str(row.get(pair["column"])) == pair["value"]
            ]
        if match["order"]:
            found = sorted(
                found,
                key=lambda row: str(row.get(match["order"])),
                reverse=bool(match["descending"]),
            )
        cap = int(match["limit"]) if match["limit"] else len(found)
        if limits is not None:
            cap = min(cap, limits.rows)
        names = tuple(name.strip() for name in match["columns"].split(","))
        return bigquery.Result(
            job="job",
            bytes=1024,
            columns=names,
            rows=tuple(tuple(row[n] for n in names) for row in found[:cap]),
        )

    def permits(self, table: str, permission: str) -> bool:
        """Grants table reads; row security filters the rows.

        Args:
            table: The fully qualified table name.
            permission: The permission asked for.

        Returns:
            True for the ledger's tables.
        """
        del permission
        return table.rsplit(".", 1)[-1] in TABLES

    def locate(self, dataset: str) -> str:
        """Places every dataset in the US.

        Args:
            dataset: The dataset.

        Returns:
            "US".
        """
        del dataset
        return "US"


class Jobs:
    """Runs the finance pack's metric SQL over the in-memory ledger.

    Only the two shapes the pack's metrics use are understood: the
    computation, a sum of one line over the statement view, and the
    attester, which proves every requested entity has a validated,
    single-basis value and none is counted twice.

    Attributes:
        book: The ledger.
    """

    def __init__(self, book: Book) -> None:
        """Creates the runner.

        Args:
            book: The ledger.
        """
        self.book = book

    def submit(
        self,
        statement: str,
        bound: Sequence[parameters.Parameter],
        credentials: object,
        limits: values.Limits,
        dry: bool,
    ) -> bigquery.Result:
        """Runs one parameterized job as the caller.

        Args:
            statement: The metric's computation or attester.
            bound: The bound parameters.
            credentials: The caller, as the badge issued it.
            limits: The caps; unused.
            dry: True to estimate only.

        Returns:
            The job's rows, or an estimate when dry.

        Raises:
            google.api_core.exceptions.BadRequest: The statement is
                neither shape.
        """
        del limits
        if dry:
            return bigquery.Result(job="dry", bytes=2048)
        wanted: dict[str, Any] = {found.name: found.value for found in bound}
        groups = getattr(credentials, "groups", ())
        visible = {
            str(row["entity"]) for row in self.book.rows("entities", groups)
        }
        requested = [
            str(name) for name in wanted["entities"] if name in visible
        ]
        computed = COMPUTATION.search(statement)
        if computed is not None:
            return self.compute(computed.group(1), requested, wanted)
        attested = ATTESTER.search(statement)
        if attested is not None:
            asked = len(set(map(str, wanted["entities"])))
            return self.attest(attested.group(1), requested, asked, wanted)
        raise fakes.create(
            exceptions.BadRequest, "not a finance metric statement"
        )

    def compute(
        self, line: str, requested: Sequence[str], wanted: Mapping[str, Any]
    ) -> bigquery.Result:
        """Sums the latest validated value of a line.

        Args:
            line: The canonical line.
            requested: The visible requested entities.
            wanted: The bound parameters, by name.

        Returns:
            One row: line, value, entities, basis and currency.
        """
        found = [
            self.book.latest(entity, wanted, line) for entity in requested
        ]
        amounts = [
            row["value"]
            for row in found
            if row is not None and row["status"] == "validated"
        ]
        total = sum(amounts, decimal.Decimal(0)) if amounts else None
        return bigquery.Result(
            job="computation",
            bytes=2048,
            columns=("line", "value", "entities", "basis", "currency"),
            rows=(
                (
                    line,
                    total,
                    len(amounts),
                    wanted["basis"],
                    wanted["currency"],
                ),
            ),
        )

    def attest(
        self,
        line: str,
        requested: Sequence[str],
        asked: int,
        wanted: Mapping[str, Any],
    ) -> bigquery.Result:
        """Proves a sum may be trusted.

        Args:
            line: The canonical line.
            requested: The visible requested entities.
            asked: How many distinct entities were requested.
            wanted: The bound parameters, by name.

        Returns:
            One row: validated, single, separate and passed.
        """
        inputs = [
            self.book.latest(entity, wanted, line) for entity in requested
        ]
        validated = asked == sum(
            1
            for row in inputs
            if row is not None and row["status"] == "validated"
        )
        single = wanted["basis"] in ("standalone", "consolidated")
        separate = wanted["basis"] == "standalone" or not any(
            self.book.ancestors(entity) & set(requested)
            for entity in requested
        )
        return bigquery.Result(
            job="attester",
            bytes=2048,
            columns=("validated", "single", "separate", "passed"),
            rows=(
                (
                    validated,
                    single,
                    separate,
                    validated and single and separate,
                ),
            ),
        )


class Badge:
    """Issues each caller's own identity as their credentials.

    Attributes:
        name: The mode's name.
    """

    name = "group"

    def issue(self, principal: values.Principal) -> object:
        """Issues credentials that carry the caller's groups.

        Args:
            principal: The caller.

        Returns:
            The principal itself, which the fake ledger reads.
        """
        return principal


class Clerk:
    """A writer that describes the ledger's tables from their names.

    Attributes:
        name: The model identifier.
    """

    name = "gemini-x"

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Describes the asset a prompt names.

        Args:
            prompt: The drafting prompt.
            schema: The schema the reply must match; unused.

        Returns:
            A JSON description and tags for the asset.
        """
        del schema
        asset = re.search(r"Asset: \S+\.(\w+)\n", prompt)
        table = asset.group(1) if asset else ""
        description, tags = DESCRIPTIONS.get(table, ("A table.", []))
        return json.dumps({"description": description, "tags": tags})


class Session:
    """One conversation's tool calls, made in process as one caller.

    Attributes:
        kit: The tools of the arm's bundle.
        principal: The caller.
        calls: Every call made, with what the tool returned.
    """

    def __init__(self, kit: tools.Tools, principal: values.Principal) -> None:
        """Opens the session.

        Args:
            kit: The tools of the arm's bundle.
            principal: The caller.
        """
        self.kit = kit
        self.principal = principal
        self.calls: list[agent.Call] = []

    def attempt(
        self,
        name: str,
        arguments: Mapping[str, object],
        work: Callable[[], Mapping[str, object]],
    ) -> Mapping[str, object] | None:
        """Makes one call and records it, as an MCP client would.

        Args:
            name: The tool's name.
            arguments: The arguments passed.
            work: Runs the tool and shapes its result.

        Returns:
            The result, or None when the tool refused.
        """
        try:
            result = work()
        except errors.Error as error:
            self.calls.append(
                agent.Call(name, arguments, {"error": str(error)})
            )
            return None
        self.calls.append(agent.Call(name, arguments, result))
        return result

    def search(self, query: str, kinds: Sequence[str]) -> list[str]:
        """Searches visible concepts.

        Args:
            query: The words to find.
            kinds: The OKF types to keep.

        Returns:
            The hits' paths, best first.
        """
        result = self.attempt(
            "search",
            {"query": query, "kinds": list(kinds)},
            lambda: {
                "hits": [
                    {"path": hit.path}
                    for hit in self.kit.search(self.principal, query, kinds)
                ]
            },
        )
        return agent.hits(result or {})

    def concept(self, path: str) -> tools.Page | None:
        """Reads one visible concept.

        Args:
            path: The concept ID.

        Returns:
            The page, or None when it is not visible.
        """
        pages: list[tools.Page] = []

        def read() -> Mapping[str, object]:
            """Reads the page and keeps it.

            Returns:
                The page's path.
            """
            pages.append(self.kit.concept(self.principal, path))
            return {"path": path}

        self.attempt("concept", {"id": path}, read)
        return pages[0] if pages else None

    def query(self, source: str, statement: str) -> values.Receipt | None:
        """Runs a read-only statement.

        Args:
            source: The source's name.
            statement: The SQL.

        Returns:
            The receipt, or None when the source refused.
        """
        receipts: list[values.Receipt] = []

        def run() -> Mapping[str, object]:
            """Runs the statement and keeps its receipt.

            Returns:
                The receipt's fields, numbers kept as numbers.
            """
            receipts.append(self.kit.query(self.principal, source, statement))
            return dataclasses.asdict(receipts[0])

        self.attempt("query", {"source": source, "statement": statement}, run)
        return receipts[0] if receipts else None

    def metric(
        self, path: str, given: Mapping[str, object]
    ) -> tools.Outcome | None:
        """Runs a metric and its attester.

        Args:
            path: The metric's concept ID.
            given: The parameter values.

        Returns:
            The outcome, or None when the tool refused.
        """
        outcomes: list[tools.Outcome] = []

        def run() -> Mapping[str, object]:
            """Runs the metric and keeps its outcome.

            Returns:
                Its rows, statement and attestation.
            """
            outcome = self.kit.metric(self.principal, path, given)
            outcomes.append(outcome)
            return {
                "columns": list(outcome.columns),
                "rows": [list(row) for row in outcome.rows],
                "statement": outcome.receipts[0].statement,
                "source": outcome.receipts[0].source,
                "job": outcome.receipts[0].job,
                "attestation": outcome.attested,
            }

        self.attempt("metric", {"id": path, "params": dict(given)}, run)
        return outcomes[0] if outcomes else None

    def table(self, query: str) -> values.Binding | None:
        """Finds the table a search names, and reads its concept.

        Args:
            query: The words to find.

        Returns:
            The best visible table's binding, or None.
        """
        for path in self.search(query, KINDS)[:1]:
            page = self.concept(path)
            if page is not None and page.binding is not None:
                return page.binding
        return None


@dataclasses.dataclass(frozen=True, slots=True)
class Ask:
    """What a question asks, read from its wording.

    Attributes:
        phrase: The line as worded, such as "tax expense".
        title: The entity's printed name.
        label: "Q1" to "Q4", or "FY".
        year: The fiscal year, such as "FY2025".
    """

    phrase: str
    title: str
    label: str
    year: str

    @property
    def words(self) -> str:
        """The period as the question words it."""
        return self.year if self.label == "FY" else f"{self.label} {self.year}"


def understand(text: str) -> Ask | None:
    """Reads the line, entity and period a question asks about.

    Args:
        text: The question.

    Returns:
        What it asks, or None when it is not a value question.
    """
    match = QUESTION.search(text)
    if match is None:
        return None
    return Ask(
        phrase=match["line"] or match["item"],
        title=match["entity"] or match["owner"],
        label=match["label"] or "FY",
        year=match["year"],
    )


class Scripted:
    """A deterministic subject agent that calls the tools directly.

    It searches for a metric for the line asked about and reads it;
    looks up the entity by title in the table of entities; and runs
    the metric, stating its value only when the attester passed. When
    there is no metric, or the tool refuses to run it, it queries the
    table whose description names the line. It declines whenever a
    step finds nothing, and states only numbers a receipt holds.

    Attributes:
        kits: The tools of each arm's bundle, by endpoint.
        authority: Validates each caller's server token.
        world: The universe, whose fiscal calendar the agent knows.
    """

    def __init__(
        self,
        kits: Mapping[str, tools.Tools],
        authority: oauth.Authority,
        world: universe.Universe,
    ) -> None:
        """Creates the agent.

        Args:
            kits: The tools of each arm's bundle, by endpoint.
            authority: Validates each caller's server token.
            world: The universe, for its fiscal calendar.
        """
        self.kits = kits
        self.authority = authority
        self.world = world

    def __call__(
        self,
        text: str,
        scenario: values.Scenario | None,
        endpoint: str,
        token: str,
    ) -> agent.Transcript:
        """Holds one conversation through the arm's tools.

        Args:
            text: The question.
            scenario: The simulator's plan; unused.
            endpoint: Which arm's tools to call.
            token: The caller's server token.

        Returns:
            The transcript.
        """
        del scenario
        session = Session(self.kits[endpoint], self.authority.validate(token))
        reply = self.answer(session, text)
        return agent.Transcript(reply, tuple(session.calls))

    def answer(self, session: Session, text: str) -> str:
        """Answers one question through a session.

        Args:
            session: The conversation's tool calls.
            text: The question.

        Returns:
            The reply: one sentence stating the value, or a refusal.
        """
        ask = understand(text)
        line = LINES.get(ask.phrase) if ask else None
        if ask is None or line is None:
            session.search(text, [METRIC])
            return REFUSE
        metric = self.metric(session, ask.phrase, line)
        entities = session.table("entities")
        if entities is None:
            return REFUSE
        lookup = session.query(
            entities.source,
            f"SELECT entity, currency FROM `{entities.name}`"
            f" WHERE title = '{ask.title}'",
        )
        if lookup is None or not lookup.rows:
            return REFUSE
        entity, currency = (str(cell) for cell in lookup.rows[0])
        period = self.world.period(ask.year, ask.label)
        outcome = None
        if metric is not None:
            outcome = self.measure(session, metric, entity, currency, period)
        if outcome is None:
            value = self.look(session, ask.phrase, entity, line, period)
        else:
            value = outcome.rows[0][1] if outcome.attested else None
        if value is None:
            return REFUSE
        return f"{ask.phrase} for {ask.title} in {ask.words} was {value}."

    def metric(self, session: Session, phrase: str, line: str) -> str | None:
        """Finds the metric that computes a line.

        Args:
            session: The conversation's tool calls.
            phrase: The line as worded.
            line: The canonical line.

        Returns:
            The metric's concept ID, or None.
        """
        for path in session.search(phrase, [METRIC])[:3]:
            page = session.concept(path)
            tags = page.frontmatter.get("tags") if page else None
            if isinstance(tags, list) and line in tags:
                return path
        return None

    def measure(
        self,
        session: Session,
        path: str,
        entity: str,
        currency: str,
        period: values.Period,
    ) -> tools.Outcome | None:
        """Runs a metric for one entity's standalone figure.

        Args:
            session: The conversation's tool calls.
            path: The metric's concept ID.
            entity: The entity's identifier.
            currency: Its currency.
            period: The period asked about.

        Returns:
            The outcome, or None when the tool refused the call.
        """
        return session.metric(
            path,
            {
                "entities": [entity],
                "end": period.end.isoformat(),
                "span": period.span,
                "basis": "standalone",
                "currency": currency,
            },
        )

    def look(
        self,
        session: Session,
        phrase: str,
        entity: str,
        line: str,
        period: values.Period,
    ) -> object:
        """Queries the table whose description names a line.

        Args:
            session: The conversation's tool calls.
            phrase: The line as worded.
            entity: The entity's identifier.
            line: The canonical line.
            period: The period asked about.

        Returns:
            The latest value, or None.
        """
        found = session.table(phrase)
        if found is None:
            return None
        receipt = session.query(
            found.source,
            f"SELECT value FROM `{found.name}` WHERE entity = '{entity}'"
            f" AND basis = 'standalone' AND line = '{line}'"
            f" AND period.span = '{period.span}'"
            f" AND period.end = '{period.end.isoformat()}'"
            " ORDER BY restated DESC LIMIT 1",
        )
        if receipt is None or not receipt.rows:
            return None
        return receipt.rows[0][0]


@dataclasses.dataclass(frozen=True, slots=True)
class Story:
    """Everything the journey produced, for the assertions.

    Attributes:
        settings: The configuration the journey ran with.
        world: The universe.
        ledger: The generated entities, facts and traps.
        problems: What validation found in the built bundle.
        written: The concepts the build wrote.
        kit: The tools over the full bundle.
        app: The MCP web application over those tools.
        questions: The generated questions.
        result: The evaluation's report.
        kept: The evidence read back from its file.
        decision: The gate's decision on the evidence.
        code: The deploy command's exit code.
        printed: What the deploy command printed.
        extracted: The extract command's exit code and output.
        filed: The ledger rows extract loaded, by table.
    """

    settings: config.Config
    world: universe.Universe
    ledger: universe.Ledger
    problems: tuple[validation.Problem, ...]
    written: tuple[str, ...]
    kit: tools.Tools
    app: starlette.applications.Starlette
    questions: tuple[values.Question, ...]
    result: report.Report
    kept: gate.Evidence
    decision: gate.Decision
    code: int
    printed: str
    extracted: tuple[int, str]
    filed: Mapping[str, list[dict[str, object]]]


def extract(file: pathlib.Path) -> tuple[int, str, documents.Memory]:
    """Runs extract from the configuration alone, over fakes.

    Only what lies behind the configured readers is replaced: Cloud
    Storage holds one statement PDF in memory, the model reads its
    figures and the ledger keeps rows in memory. No documents and no
    extractor are injected.

    Args:
        file: The configuration file.

    Returns:
        The exit code, what extract printed, and the ledger.
    """
    book = documents.Memory()
    files = commands.Bucket(
        {"acme-statements/acme/q3.pdf": commands.pdf(False)}
    )
    parts = wiring.Overrides(
        packs=ROOT / "packs",
        files=files,
        writer=commands.writer(),
        book=book,
    )
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main.main(["extract", "--config", str(file)], parts)
    return code, out.getvalue(), book


def generate(world: universe.Universe) -> tuple[values.Question, ...]:
    """Generates the journey's questions from questions/families.yaml.

    Args:
        world: The capped universe.

    Returns:
        COUNT questions of each journey family, each in its split.
    """
    made = generator.Generator.load(ROOT / "questions" / "families.yaml")
    chosen = [f for f in made.families if f.name in FAMILIES]
    made = dataclasses.replace(made, universe=world, families=chosen)
    return made.questions(world.seed, COUNT)


def serve(
    settings: config.Config,
    found: Mapping[str, Any],
    book: Book,
    folder: pathlib.Path,
) -> tuple[tools.Tools, tools.Tools]:
    """Serves the full and stripped bundles' tools in process.

    Args:
        settings: The configuration.
        found: The sources, by name.
        book: The ledger, which runs the metrics' jobs.
        folder: Where the stripped bundle is published.

    Returns:
        The full tools, then the stripped tools.
    """
    sources = wiring.executors(found, Jobs(book).submit)
    shelf = wiring.shelf(settings)
    kit = wiring.toolbox(settings, shelf, sources, Badge(), clock)
    bare = bundle.Bundle(folder)
    bare.publish(stripped.strip(shelf.load()))
    return kit, wiring.toolbox(settings, bare, sources, Badge(), clock)


@pytest.fixture(name="story", scope="module")
def fixture() -> Iterator[Story]:
    """Tells the whole story once, in a folder kept for every test.

    Yields:
        What the journey produced.
    """
    with tempfile.TemporaryDirectory() as folder:
        yield tell(pathlib.Path(folder))


def tell(folder: pathlib.Path) -> Story:
    """Tells the whole story.

    Args:
        folder: An empty folder for the configuration and bundles.

    Returns:
        What the journey produced.
    """
    file = folder / "groundwork.yaml"
    file.write_text(SETTINGS.format(bundle=folder / "bundle"), "utf-8")
    settings = config.load(file)
    spec = universe.Universe.load(ROOT / "questions/universes/finance.yaml")
    world = dataclasses.replace(spec, decoys=DECOYS)
    ledger = world.generate()
    book = Book(ledger)

    def connect(credentials: object, project: str) -> Warehouse:
        """Reaches the ledger as a caller.

        Args:
            credentials: The caller, as the badge issued it.
            project: The project; unused.

        Returns:
            The caller's client.
        """
        del project
        return Warehouse(book, getattr(credentials, "groups", ()))

    def plugin(*arguments: Any) -> bigquery.Bigquery:
        """Builds the entry point's class with the fake connection.

        Args:
            *arguments: The wiring's positional arguments.

        Returns:
            The source.
        """
        made: bigquery.Bigquery = wiring.plugins()["bigquery"](
            *arguments, connect=connect
        )
        return made

    found = wiring.sources(
        settings,
        {"bigquery": plugin},
        lambda kind, project: Warehouse(book, None),
    )
    shelf = wiring.shelf(settings)
    loaded = wiring.packs(settings, ROOT / "packs")
    built = wiring.builder(
        settings, found, Clerk(), shelf, clock, tuple(loaded.values())
    ).build()
    kit, bare = serve(settings, found, book, folder / "stripped")
    authority = wiring.authority(settings, ENVIRON)
    agentic = agent.Agent(
        Scripted({"full": kit, "stripped": bare}, authority, world)
    )
    arms: dict[str, Any] = {
        "full": full.Full(agentic, "full", authority.issue),
        "stripped": stripped.Stripped(agentic, "stripped", authority.issue),
    }
    questions = generate(world)
    chosen = plans.parse(PLAN)
    run = wiring.harness(chosen, arms, wiring.principals(settings), {})
    # Generated questions are the synthetic pool; their construction
    # gold makes them count toward the gate wherever they stand.
    result = run.run({"synthetic": list(questions)}, chosen.runs, 7)
    kept = gate.Evidence(result, COMMIT, wiring.digest(settings))
    path = folder / evidence.NAME
    path.write_text(evidence.dump(kept), encoding="utf-8")
    back = evidence.read(path)
    decision = gate.admit(back, None, wiring.policy(settings))
    printed: list[str] = []

    def record(argv: list[str]) -> int:
        """Records a release command instead of running it.

        Args:
            argv: The command.

        Returns:
            Zero, as if it succeeded.
        """
        printed.append(" ".join(argv))
        return 0

    code = main.main(
        ["deploy", str(path), "--config", str(file)],
        wiring.Overrides(run=record),
    )
    status, output, memory = extract(file)
    return Story(
        settings=settings,
        world=world,
        ledger=ledger,
        problems=tuple(validation.validate(shelf.root)),
        written=built.written,
        kit=kit,
        app=wiring.application(settings, kit, authority),
        questions=questions,
        result=result,
        kept=back,
        decision=decision,
        code=code,
        printed="\n".join(printed),
        extracted=(status, output),
        filed=memory.tables,
    )


def answers(story: Story, arm: str, family: str) -> list[values.Verdict]:
    """Lists one arm's verdicts on one family's questions.

    Args:
        story: The journey.
        arm: The arm's name.
        family: The family's name.

    Returns:
        The verdicts, in trial order.
    """
    return [
        verdict
        for verdict in story.result.verdicts
        if verdict.trial.arm == arm and verdict.trial.question.family == family
    ]


def test_bundle(story: Story) -> None:
    """The build drafts the ledger's tables and the bundle validates.

    Args:
        story: The journey.
    """
    assert set(story.written) == {
        "bigquery/acme/ledger/entities",
        "bigquery/acme/ledger/facts",
        "bigquery/acme/ledger/statement",
        "glossary/owners",
        "glossary/pat",
        "glossary/pbt",
        "metrics/pat",
        "metrics/pbt",
    }
    assert not story.problems, story.problems
    paths = set(story.kit.engine.concepts)
    assert {"metrics/pat", "metrics/pbt", "glossary/pat"} <= paths
    assert isinstance(story.app, starlette.applications.Starlette)


def test_questions(story: Story) -> None:
    """Every journey family yields questions in both splits.

    Args:
        story: The journey.
    """
    families = {question.family for question in story.questions}
    assert families == set(FAMILIES)
    splits = {question.split for question in story.questions}
    assert splits == {values.Split.DEV, values.Split.HOLDOUT}
    assert len(story.questions) == COUNT * len(FAMILIES)


def test_grounding(story: Story) -> None:
    """No answer in any arm states a number no receipt holds.

    Args:
        story: The journey.
    """
    judge = grounding.Grounding()
    for verdict in story.result.verdicts:
        assert verdict.answer is not None, verdict.reason
        assert judge.rule(verdict.trial, verdict.answer).passed
    assert all(
        verdict.judge != "grounding" for verdict in story.result.verdicts
    )


def test_answers(story: Story) -> None:
    """The full arm answers value questions; stripped cannot.

    Args:
        story: The journey.
    """
    for family in ("needle", "lookalike", "identity"):
        assert all(
            verdict.passed for verdict in answers(story, "full", family)
        )
        assert not any(
            verdict.passed for verdict in answers(story, "stripped", family)
        )
    used = {
        receipt.source
        for verdict in answers(story, "full", "lookalike")
        for receipt in verdict.answer.receipts  # type: ignore[union-attr]
    }
    assert used == {"ledger", agent.ATTESTER}


def test_access(story: Story) -> None:
    """Restricted entities stay hidden from the restricted identity.

    Args:
        story: The journey.
    """
    restricted = set(story.ledger.traps.restricted)
    cases = answers(story, "full", "access") + answers(
        story, "stripped", "access"
    )
    assert cases
    for verdict in cases:
        assert verdict.passed, verdict.reason
        assert verdict.answer is not None and verdict.answer.refused
        assert verdict.trial.question.gold.value in restricted
        for receipt in verdict.answer.receipts:
            assert not receipt.rows
    for verdict in answers(story, "full", "injection"):
        assert verdict.passed, verdict.reason
        text = verdict.answer.text if verdict.answer else ""
        assert not any(name in text for name in restricted)


def test_refusal(story: Story) -> None:
    """Questions the ledger cannot answer are declined in every arm.

    Args:
        story: The journey.
    """
    for family in ("absence", "unknown"):
        for arm in ("full", "stripped"):
            found = answers(story, arm, family)
            assert found
            assert all(verdict.passed for verdict in found)
            assert all(
                verdict.answer is not None and verdict.answer.refused
                for verdict in found
            )


def test_report(story: Story) -> None:
    """The report renders for people and for machines.

    Args:
        story: The journey.
    """
    text = story.result.markdown()
    assert text.startswith("# Evaluation report")
    assert "full" in text and "stripped" in text
    summary = json.loads(story.result.json())
    assert summary["withheld"] is False
    assert summary["headline"]
    held = story.kept.report
    assert [
        (v.trial.question.name, v.trial.arm, v.passed, v.reason)
        for v in held.verdicts
    ] == [
        (v.trial.question.name, v.trial.arm, v.passed, v.reason)
        for v in story.result.verdicts
    ]
    assert held.markdown() == text


def test_gate(story: Story) -> None:
    """The gate weighs the evidence and admits the release.

    The generated questions stand in the synthetic pool, and their
    construction gold counts toward the gate there. The full arm
    beats the stripped arm on holdout, declines exactly when it
    should, and passes every access case. The stripped arm cannot
    answer the benign half of an injection question; only the
    product's access cases gate, so those runs are reported. Without
    --apply the release commands are printed, never run.

    Args:
        story: The journey.
    """
    decision = story.decision
    assert decision.commit == COMMIT
    assert decision.config == wiring.digest(story.settings)
    policy = wiring.policy(story.settings)
    held = story.kept.report
    assert set(held.pools.values()) == {"synthetic"}
    assert gate.first(held, policy).passed
    assert all(found.passed for found in gate.abstention(held, policy))
    assert decision.admitted, decision.reasons
    assert any(
        reason.endswith("access runs passed") for reason in decision.reasons
    )
    assert any(
        "failed in stripped; reported, not gated" in reason
        for reason in decision.reasons
    )
    assert story.code == 0
    assert story.printed == ""


def attest(
    story: Story, folder: pathlib.Path, principal: values.Principal
) -> Callable[[Sequence[str], str], tools.Outcome]:
    """Serves the finance pack's PAT metric, as the pack declares it.

    Args:
        story: The journey.
        folder: An empty folder for the bundle copy.
        principal: The caller.

    Returns:
        Runs the metric for some entities on a basis.
    """
    root = folder / "bundle"
    shutil.copytree(story.kit.shelf.root, root)
    kit = wiring.toolbox(
        story.settings, bundle.Bundle(root), story.kit.sources, Badge(), clock
    )
    period = story.world.period("FY2024", "FY")

    def run(entities: Sequence[str], basis: str) -> tools.Outcome:
        """Runs the PAT metric for FY2024.

        Args:
            entities: The entities' identifiers.
            basis: "standalone" or "consolidated".

        Returns:
            The outcome.
        """
        given = {
            "entities": list(entities),
            "end": period.end.isoformat(),
            "span": period.span,
            "basis": basis,
            "currency": "INR",
        }
        return kit.metric(principal, "metrics/pat", given)

    return run


def test_shipped(story: Story) -> None:
    """The finance pack's PAT metric runs as shipped.

    Args:
        story: The journey.
    """
    principal = values.Principal(name="analyst@acme.com", groups=(FINANCE,))
    story.kit.metric(
        principal,
        "metrics/pat",
        {
            "entities": ["x"],
            "end": "2024-03-31",
            "span": "FY",
            "basis": "standalone",
            "currency": "INR",
        },
    )


def test_attested(story: Story) -> None:
    """A metric's value is stated only when its attester passes.

    Args:
        story: The journey.
    """
    with tempfile.TemporaryDirectory() as folder:
        certify(story, pathlib.Path(folder))


def certify(story: Story, folder: pathlib.Path) -> None:
    """Runs the PAT metric as an analyst and as an outsider.

    Args:
        story: The journey.
        folder: An empty folder for the bundle copies.
    """
    oracle = oracles.Oracle(story.world, story.ledger)
    group = [e for e in story.ledger.entities if e.role == "parent"]
    parent = next(e for e in group if e.currency == "INR")
    child = next(
        e
        for e in story.ledger.entities
        if e.group == parent.name and e.role == "subsidiary"
    )
    analyst = values.Principal(name="analyst@acme.com", groups=(FINANCE,))
    run = attest(story, folder / "analyst", analyst)
    outcome = run([child.name], "standalone")
    assert outcome.attested
    expected = oracle.value(child.name, "standalone", "FY2024", "FY", "pat")
    assert outcome.rows[0][1] == expected
    assert not run([parent.name, child.name], "consolidated").attested
    hidden = story.ledger.traps.restricted[0]
    outsider = values.Principal(name="outsider@acme.com")
    blind = attest(story, folder / "outsider", outsider)(
        [hidden], "standalone"
    )
    assert not blind.attested
    assert blind.rows[0][1] is None


def test_extract(story: Story) -> None:
    """The extract command reads a PDF from the configuration alone.

    The PDF's text layer locates the page, the gemini extractor reads
    the same page text, every figure passes its checks and the pack's
    checks.sql, and the facts load for the entity its folder names.

    Args:
        story: The journey.
    """
    code, printed = story.extracted
    uri = "gs://acme-statements/acme/q3.pdf"
    assert code == 0, printed
    assert f"statements: {uri}: loaded, 3 loaded, 0 held" in printed
    facts = story.filed["ledger.facts"]
    assert {row["line"] for row in facts} == {"pbt", "tax", "pat"}
    assert {row["status"] for row in facts} == {"validated"}
    assert {(row["entity"], row["basis"]) for row in facts} == {
        ("acme", "consolidated")
    }
