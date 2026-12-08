# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The ledger: checked facts loaded into BigQuery.

The ledger is four objects in the "ledger" dataset:

    entities    one row per entity, with its parent for hierarchies
    documents   one row per document and extractor that was read
    facts       append-only; one row per line, period, basis and
                document, with its checks and status
    statement   a view of the latest validated value of each line,
                pivoted per entity, basis, currency and period

A restatement appends a new row; it never overwrites the earlier
filing's. Loading is idempotent: the facts one extractor read from one
document are replaced as a unit, in one transaction, so a rerun after
a crash never duplicates them. A document is recorded as "loading"
before its facts and "loaded" after, and only "loaded" counts as
read. Documents with no statement pages are recorded "unlocated"
and those with pages but no facts "empty": both count as read, and
gaps lists them, with any read a crash left "loading", for reports.
Every column name is one word; the period is a nested STRUCT.
An entity's published flag says whether its statements are public.

create also applies the row access policies the packs ask for, each
granting its rows to the principals configuration names. Once a
table has any policy, a principal sees only the rows some policy
grants them.

Ledger writes and reads through an injected Client; connect builds
the real one over BigQuery.

Example:
    >>> "period STRUCT<start DATE, `end` DATE" in FACTS
    True
    >>> kind(True), kind(3), kind("x")
    ('BOOL', 'INT64', 'STRING')
    >>> print(grant(Policy("open", "ledger.facts", "TRUE",
    ...                    ("group:a@example.com",))))
    CREATE OR REPLACE ROW ACCESS POLICY open ON `ledger.facts`
    GRANT TO ("group:a@example.com")
    FILTER USING (TRUE)
"""

import dataclasses
import datetime
import decimal
import importlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from groundwork.core import errors
from groundwork.core import values

# Protocol stubs state the contract in their docstrings, so the Returns
# sections describe behaviour the stub body cannot show, and pylint
# wrongly infers that calls through them return nothing.
# pylint: disable=redundant-returns-doc,assignment-from-no-return

ENTITIES = """\
CREATE TABLE IF NOT EXISTS `ledger.entities` (
  entity STRING NOT NULL OPTIONS (description = 'The entity identifier.'),
  name STRING,
  identifiers STRUCT<cin STRING, isin STRING, lei STRING, cik STRING>,
  parent STRING OPTIONS (description = 'The entity that consolidates it.'),
  currency STRING,
  fiscal INT64 OPTIONS (description = 'The month its fiscal year ends.'),
  published BOOL OPTIONS (description = 'Its statements are public.')
)"""

PUBLISHED = """\
ALTER TABLE `ledger.entities`
ADD COLUMN IF NOT EXISTS published BOOL"""

DOCUMENTS = """\
CREATE TABLE IF NOT EXISTS `ledger.documents` (
  document STRING NOT NULL OPTIONS (description = 'SHA-256 of the bytes.'),
  uri STRING NOT NULL,
  generation INT64,
  entity STRING,
  kind STRING,
  pages STRUCT<total INT64, located ARRAY<INT64>>,
  ocr BOOL,
  extractor STRUCT<name STRING, version STRING>,
  status STRING,
  replacement STRING,
  loaded TIMESTAMP NOT NULL
)"""

FACTS = """\
CREATE TABLE IF NOT EXISTS `ledger.facts` (
  entity STRING NOT NULL,
  basis STRING NOT NULL,
  period STRUCT<start DATE, `end` DATE, span STRING, derived BOOL>,
  line STRING NOT NULL,
  element STRING,
  label STRING,
  value NUMERIC NOT NULL,
  currency STRING NOT NULL,
  scale STRING,
  document STRING,
  extractor STRING,
  page INT64,
  text STRING,
  restated BOOL,
  checks ARRAY<STRING>,
  status STRING NOT NULL,
  loaded TIMESTAMP NOT NULL
)
CLUSTER BY entity, line"""

STATEMENT = """\
CREATE OR REPLACE VIEW `ledger.statement` AS
WITH latest AS (
  SELECT facts.*
  FROM `ledger.facts` AS facts
  WHERE facts.status = 'validated'
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY facts.entity, facts.basis, facts.currency, facts.line,
      facts.period.start, facts.period.`end`, facts.period.span
    ORDER BY facts.loaded DESC) = 1
)
SELECT
  entity,
  basis,
  currency,
  STRUCT(
    period.start AS start,
    period.`end` AS `end`,
    period.span AS span,
    LOGICAL_OR(period.derived) AS derived) AS period,
  MAX(IF(line = 'pbt', value, NULL)) AS pbt,
  MAX(IF(line = 'tax', value, NULL)) AS tax,
  MAX(IF(line = 'pat', value, NULL)) AS pat,
  MAX(IF(line = 'owners', value, NULL)) AS owners,
  MAX(IF(line = 'minority', value, NULL)) AS minority,
  MAX(IF(line = 'exceptional', value, NULL)) AS exceptional
FROM latest
GROUP BY entity, basis, currency, period.start, period.`end`, period.span"""

DDL = (ENTITIES, PUBLISHED, DOCUMENTS, FACTS, STATEMENT)

GRANT = """\
CREATE OR REPLACE ROW ACCESS POLICY {name} ON `{table}`
GRANT TO ({readers})
FILTER USING ({filter})"""
WORD = re.compile(r"^[a-z]+$")
TABLE = re.compile(r"^[a-z]+\.[a-z]+$")
PART = r"[^\s@\"'\\]+"
READER = re.compile(rf"^(group|user):{PART}@{PART}\.{PART}$")

SEEN = """\
SELECT COUNT(*) AS found
FROM `ledger.documents` AS documents
WHERE documents.document = @document
  AND documents.extractor.name = @extractor
  AND documents.status IN ('loaded', 'unlocated', 'empty')"""

GAPS = """\
SELECT
  documents.document,
  documents.uri,
  documents.extractor.name AS extractor,
  documents.status
FROM `ledger.documents` AS documents
WHERE TRUE
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY documents.document, documents.extractor.name
  ORDER BY documents.loaded DESC) = 1
  AND documents.status != 'loaded'
ORDER BY documents.document, extractor"""

REPLACE = """\
BEGIN TRANSACTION;
DELETE FROM `ledger.facts`
WHERE document = @document AND extractor = @extractor;
INSERT INTO `ledger.facts` (
  entity, basis, period, line, element, label, value, currency, scale,
  document, extractor, page, text, restated, checks, status, loaded)
SELECT
  JSON_VALUE(entry, '$.entity'),
  JSON_VALUE(entry, '$.basis'),
  STRUCT(
    DATE(JSON_VALUE(entry, '$.period.start')) AS start,
    DATE(JSON_VALUE(entry, '$.period.end')) AS `end`,
    JSON_VALUE(entry, '$.period.span') AS span,
    CAST(JSON_VALUE(entry, '$.period.derived') AS BOOL) AS derived),
  JSON_VALUE(entry, '$.line'),
  JSON_VALUE(entry, '$.element'),
  JSON_VALUE(entry, '$.label'),
  CAST(JSON_VALUE(entry, '$.value') AS NUMERIC),
  JSON_VALUE(entry, '$.currency'),
  JSON_VALUE(entry, '$.scale'),
  JSON_VALUE(entry, '$.document'),
  JSON_VALUE(entry, '$.extractor'),
  CAST(JSON_VALUE(entry, '$.page') AS INT64),
  JSON_VALUE(entry, '$.text'),
  CAST(JSON_VALUE(entry, '$.restated') AS BOOL),
  ARRAY(
    SELECT JSON_VALUE(reason)
    FROM UNNEST(JSON_QUERY_ARRAY(entry, '$.checks')) AS reason),
  JSON_VALUE(entry, '$.status'),
  TIMESTAMP(JSON_VALUE(entry, '$.loaded'))
FROM UNNEST(JSON_QUERY_ARRAY(@rows)) AS entry;
COMMIT TRANSACTION;"""

EARLIER = """\
SELECT
  facts.entity, facts.basis, facts.period, facts.line, facts.element,
  facts.label, CAST(facts.value AS STRING) AS value, facts.currency,
  facts.scale, facts.document, facts.page, facts.text, facts.restated,
  facts.status
FROM `ledger.facts` AS facts
WHERE facts.entity = @entity
  AND facts.basis = @basis
  AND facts.status = 'validated'
ORDER BY facts.loaded"""

TYPES = (
    (bool, "BOOL"),
    (int, "INT64"),
    (float, "FLOAT64"),
    (decimal.Decimal, "NUMERIC"),
    (datetime.datetime, "TIMESTAMP"),
    (datetime.date, "DATE"),
)


GAP = ("document", "uri", "extractor", "status")


@dataclasses.dataclass(frozen=True, slots=True)
class Policy:
    """A row access policy on a ledger table.

    Attributes:
        name: The policy's one-word name.
        table: The table it guards, as dataset.table.
        filter: The SQL condition the granted rows meet.
        readers: The principals granted the rows, each "group:" or
            "user:" and an email.
    """

    name: str
    table: str
    filter: str
    readers: tuple[str, ...]


def grant(policy: Policy) -> str:
    """Writes the statement that applies one row access policy.

    Names written into the SQL text are checked first, since SQL
    cannot take them as parameters.

    Args:
        policy: The policy.

    Returns:
        CREATE OR REPLACE ROW ACCESS POLICY for the policy.

    Raises:
        groundwork.core.errors.Invalid: The name is not one word, the
            table is not dataset.table, no reader is given, a reader
            is not a group or user principal, or the filter holds more
            than one statement.
    """
    where = f"row access policy {policy.name!r}"
    if not WORD.match(policy.name) or not TABLE.match(policy.table):
        raise errors.Invalid(f"{where}: the name or table is malformed")
    if not policy.readers:
        raise errors.Invalid(f"{where}: no reader is granted")
    for reader in policy.readers:
        if not READER.match(reader):
            raise errors.Invalid(f"{where}: {reader!r} is not a principal")
    if ";" in policy.filter or not policy.filter.strip():
        raise errors.Invalid(f"{where}: the filter is one condition")
    return GRANT.format(
        name=policy.name,
        table=policy.table,
        readers=", ".join(f'"{reader}"' for reader in policy.readers),
        filter=policy.filter.strip(),
    )


@dataclasses.dataclass(frozen=True, slots=True)
class Gap:
    """A document read that did not end with facts loaded.

    Attributes:
        document: The document's digest.
        uri: Where the document lives.
        extractor: The extractor's name.
        status: "unlocated", "empty" or "loading".
    """

    document: str
    uri: str
    extractor: str
    status: str


class Client(Protocol):
    """Runs statements and inserts rows in BigQuery.

    Implementations: Remote, over the BigQuery library, and fakes.
    """

    def query(
        self, statement: str, parameters: Mapping[str, object]
    ) -> Sequence[Mapping[str, object]]:
        """Runs a parameterized statement.

        Args:
            statement: The SQL, using @name parameters.
            parameters: The value of each parameter.

        Returns:
            The result rows, as column-to-value mappings.
        """
        ...

    def insert(
        self, table: str, rows: Sequence[Mapping[str, object]]
    ) -> Sequence[object]:
        """Streams rows into a table.

        Args:
            table: The table, such as "ledger.facts".
            rows: The rows, as JSON-ready mappings.

        Returns:
            The errors BigQuery reported; empty on success.
        """
        ...


def kind(value: object) -> str:
    """Names the BigQuery type of a parameter value.

    Args:
        value: The value.

    Returns:
        The type name; "STRING" for text and anything unknown.
    """
    for python, name in TYPES:
        if isinstance(value, python):
            return name
    return "STRING"


class Remote:
    """The Client over the google-cloud-bigquery library.

    Attributes:
        client: The bigquery.Client.
        module: The google.cloud.bigquery module.
    """

    def __init__(self, client: Any, module: Any) -> None:
        """Creates the client.

        Args:
            client: The bigquery.Client.
            module: The google.cloud.bigquery module.
        """
        self.client = client
        self.module = module

    def parameter(self, name: str, value: object) -> Any:
        """Builds one query parameter.

        Args:
            name: The parameter's name.
            value: Its value; a list or tuple becomes an array.

        Returns:
            The BigQuery query parameter.
        """
        if isinstance(value, (list, tuple)):
            return self.module.ArrayQueryParameter(
                name, kind(value[0]) if value else "STRING", list(value)
            )
        return self.module.ScalarQueryParameter(name, kind(value), value)

    def query(
        self, statement: str, parameters: Mapping[str, object]
    ) -> list[dict[str, object]]:
        """Runs a parameterized statement and waits for its rows.

        Args:
            statement: The SQL, using @name parameters.
            parameters: The value of each parameter.

        Returns:
            The result rows, as column-to-value mappings.
        """
        config = self.module.QueryJobConfig(
            query_parameters=[
                self.parameter(name, value)
                for name, value in parameters.items()
            ]
        )
        job = self.client.query(statement, job_config=config)
        return [dict(row.items()) for row in job.result()]

    def insert(
        self, table: str, rows: Sequence[Mapping[str, object]]
    ) -> list[object]:
        """Streams rows into a table.

        Args:
            table: The table, such as "ledger.facts".
            rows: The rows, as JSON-ready mappings.

        Returns:
            The errors BigQuery reported; empty on success.
        """
        return list(self.client.insert_rows_json(table, [*map(dict, rows)]))


def connect(project: str | None = None) -> Remote:
    """Creates the real client with application default credentials.

    Args:
        project: The project to bill, or None for the default.

    Returns:
        The client.
    """
    # The library is imported only where a real client is built.
    bigquery = importlib.import_module("google.cloud.bigquery")
    return Remote(bigquery.Client(project=project), bigquery)


def now() -> datetime.datetime:
    """Gives the current time, the default clock for load stamps.

    Returns:
        The current time in UTC.
    """
    return datetime.datetime.now(datetime.timezone.utc)


def encode(
    fact: values.Fact,
    extractor: str,
    reasons: Sequence[str],
    loaded: datetime.datetime,
) -> dict[str, object]:
    """Writes a fact as a ledger.facts row.

    Args:
        fact: The fact.
        extractor: The name of the extractor that read it.
        reasons: The reasons it is held, if any.
        loaded: When it was loaded.

    Returns:
        The JSON-ready row.
    """
    return {
        "entity": fact.entity,
        "basis": fact.basis,
        "period": {
            "start": fact.period.start.isoformat(),
            "end": fact.period.end.isoformat(),
            "span": fact.period.span,
            "derived": fact.period.derived,
        },
        "line": fact.line,
        "element": fact.element,
        "label": fact.label,
        "value": str(fact.value),
        "currency": fact.currency,
        "scale": fact.scale,
        "document": fact.document,
        "extractor": extractor,
        "page": fact.page,
        "text": fact.text,
        "restated": fact.restated,
        "checks": list(reasons),
        "status": fact.status,
        "loaded": loaded.isoformat(),
    }


def day(node: object) -> datetime.date:
    """Reads a date from a result cell.

    Args:
        node: A date, or its ISO text.

    Returns:
        The date.

    Raises:
        groundwork.core.errors.Invalid: The cell is not a date.
    """
    if isinstance(node, datetime.date):
        return node
    if isinstance(node, str):
        return datetime.date.fromisoformat(node)
    raise errors.Invalid(f"ledger: {node!r} is not a date")


def decode(row: Mapping[str, object]) -> values.Fact:
    """Reads a ledger.facts row back into a fact.

    Args:
        row: The row, with period as a nested mapping.

    Returns:
        The fact.

    Raises:
        groundwork.core.errors.Invalid: The row is malformed.
    """
    period = row.get("period")
    if not isinstance(period, dict):
        raise errors.Invalid("ledger: a fact row has no period")
    page = row.get("page")
    document, text = row.get("document"), row.get("text")
    return values.Fact(
        entity=str(row["entity"]),
        basis=str(row["basis"]),
        period=values.Period(
            start=day(period.get("start")),
            end=day(period.get("end")),
            span=str(period.get("span")),
            derived=period.get("derived") is True,
        ),
        line=str(row["line"]),
        value=decimal.Decimal(str(row["value"])),
        currency=str(row["currency"]),
        element=str(row.get("element") or ""),
        label=str(row.get("label") or ""),
        scale=str(row.get("scale") or "units"),
        document=None if document is None else str(document),
        page=int(page) if isinstance(page, (int, str)) else None,
        text=None if text is None else str(text),
        restated=row.get("restated") is True,
        status=str(row.get("status") or "validated"),
    )


@dataclasses.dataclass(frozen=True)
class Ledger:
    """Reads and appends ledger rows through a client.

    Attributes:
        client: Runs statements and inserts rows.
        clock: Gives the time stamped on loaded rows.
        policies: The row access policies create applies.
    """

    client: Client
    clock: Callable[[], datetime.datetime] = now
    policies: tuple[Policy, ...] = ()

    def create(self) -> None:
        """Creates the ledger and applies its row access policies.

        Side effects: runs each DDL statement, then one statement per
        policy; existing tables are kept, an existing entities table
        gains the published column, and the view and each policy are
        replaced.

        Raises:
            groundwork.core.errors.Invalid: A policy is malformed;
                nothing is run then.
        """
        grants = [grant(policy) for policy in self.policies]
        for statement in (*DDL, *grants):
            self.client.query(statement, {})

    def load(
        self,
        document: str,
        extractor: str,
        facts: Sequence[values.Fact],
        reasons: Mapping[values.Fact, Sequence[str]] | None = None,
    ) -> int:
        """Replaces the facts one extractor read from one document.

        Side effects: in one transaction, deletes the ledger.facts
        rows for the document and extractor, then inserts the facts.
        Running it twice leaves one copy, so a rerun after a crash
        never duplicates facts. The rows go in by DML rather than
        streaming, so a later delete never meets a streaming buffer.

        Args:
            document: The document's digest.
            extractor: The extractor's name.
            facts: The checked facts, validated or held for review.
            reasons: Why each held fact is held.

        Returns:
            The number of rows now loaded for the pair.
        """
        loaded = self.clock()
        given = reasons or {}
        rows = [
            encode(fact, extractor, given.get(fact, ()), loaded)
            for fact in facts
        ]
        self.client.query(
            REPLACE,
            {
                "document": document,
                "extractor": extractor,
                "rows": json.dumps(rows),
            },
        )
        return len(rows)

    def seen(self, document: str, extractor: str) -> bool:
        """Reports whether an extractor already read a document.

        Args:
            document: The document's digest.
            extractor: The extractor's name.

        Returns:
            True when ledger.documents records the pair as finished:
            "loaded", "unlocated" or "empty". A pair left "loading"
            by a crash is read again.
        """
        rows = self.client.query(
            SEEN, {"document": document, "extractor": extractor}
        )
        found = rows[0].get("found") if rows else 0
        return isinstance(found, int) and found > 0

    def gaps(self) -> tuple[Gap, ...]:
        """Lists the reads whose latest status is not "loaded".

        These are documents with no statement pages ("unlocated"),
        with pages but no facts ("empty"), or left "loading" by a
        crash, so reports can show what the ledger lacks.

        Returns:
            One gap per document and extractor, ordered by document.

        Raises:
            groundwork.core.errors.Invalid: A row is malformed.
        """
        found: list[Gap] = []
        for row in self.client.query(GAPS, {}):
            fields = [row.get(key) for key in GAP]
            if not all(isinstance(field, str) for field in fields):
                raise errors.Invalid(f"ledger: malformed gap {row!r}")
            found.append(Gap(*map(str, fields)))
        return tuple(found)

    def record(
        self,
        document: values.Document,
        extractor: str,
        pages: Sequence[int],
        status: str,
    ) -> None:
        """Appends the record that an extractor read a document.

        Args:
            document: The document.
            extractor: The extractor's name.
            pages: The located pages.
            status: "loading" before its facts load, then "loaded",
                or "unlocated" or "empty" when there was nothing to
                load.

        Raises:
            groundwork.core.errors.Invalid: BigQuery rejected the row.
        """
        row: dict[str, object] = {
            "document": document.digest,
            "uri": document.uri,
            "entity": document.entity,
            "pages": {"total": document.pages, "located": list(pages)},
            "extractor": {"name": extractor, "version": ""},
            "status": status,
            "loaded": self.clock().isoformat(),
        }
        rejected = self.client.insert("ledger.documents", [row])
        if rejected:
            raise errors.Invalid(f"ledger: document rejected: {rejected}")

    def facts(self, entity: str, basis: str) -> tuple[values.Fact, ...]:
        """Reads the validated facts already loaded for an entity.

        Args:
            entity: The entity identifier.
            basis: "standalone" or "consolidated".

        Returns:
            The facts, oldest first.

        Raises:
            groundwork.core.errors.Invalid: A row is malformed.
        """
        rows = self.client.query(EARLIER, {"entity": entity, "basis": basis})
        return tuple(decode(row) for row in rows)
