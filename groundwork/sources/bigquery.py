# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""BigQuery: tables and views, surveyed through INFORMATION_SCHEMA.

The Bigquery source reads metadata only: tables, columns, nested field
paths, descriptions, policy tags, keys and row access policies. It
re-checks the data facts a bundle asserts with small, bounded queries,
samples the distinct short values of a table's text columns, many
columns to a query, and answers a caller's SQL with the caller's own
credentials and a cap on billed bytes. Every job goes through
jobs.query, the one method the bigquery.readonly scope admits, so
Google refuses any write.

Platform access goes through a Client. The default, reach, wraps the
google-cloud-bigquery client in Cloud; tests pass a fake Client.

Typical use:

    >>> from groundwork.sources import bigquery
    >>> bigquery.check("acme.sales")
    'acme.sales'
    >>> bigquery.opening("/* totals */ with t AS (SELECT 1) SELECT 1")
    'WITH'
"""

import dataclasses
import datetime
import importlib
import json
import re
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from google.api_core import exceptions

from groundwork.core import errors
from groundwork.core import texts
from groundwork.core import values
from groundwork.sources import fingerprints
from groundwork.sources import freshness

PERMISSION = "bigquery.tables.getData"
CONTAINMENT = 0.95
SAMPLE = 10
FORBIDDEN = ("`", "'", '"', "\\", "\n", "\r")
KINDS = (("VIEW", "view"), ("MATERIALIZED VIEW", "view"))
READS = ("SELECT", "WITH")
PLACEHOLDER = re.compile(r"\?")
FAULTS = (
    exceptions.Forbidden,
    exceptions.Unauthorized,
    exceptions.NotFound,
    exceptions.BadRequest,
)
COMMENTS = re.compile(r"--[^\n]*|#[^\n]*|/\*.*?\*/", re.DOTALL)
KEYWORD = re.compile(r"[\s(]*([A-Za-z]+)")
# Words in a platform error that mark a refused write or a byte cap,
# compared in lower case.
REFUSALS = (
    "scope",
    "readonly",
    "read-only",
    "not allowed",
    "bytesbilledlimitexceeded",
    "bytes billed",
)

TABLES = (
    "SELECT table_name, table_type, creation_time"
    " FROM `{schema}.INFORMATION_SCHEMA.TABLES` ORDER BY table_name"
)
OPTIONS = (
    "SELECT table_name, option_value"
    " FROM `{schema}.INFORMATION_SCHEMA.TABLE_OPTIONS`"
    " WHERE option_name = 'description'"
)
COLUMNS = (
    "SELECT table_name, column_name, data_type"
    " FROM `{schema}.INFORMATION_SCHEMA.COLUMNS`"
    " ORDER BY table_name, ordinal_position"
)
PATHS = (
    "SELECT table_name, column_name, field_path, data_type, description,"
    " policy_tags FROM `{schema}.INFORMATION_SCHEMA.COLUMN_FIELD_PATHS`"
    " ORDER BY table_name, field_path"
)
KEYS = (
    "SELECT k.table_name, k.column_name, k.constraint_name,"
    " t.constraint_type, CONCAT(u.table_catalog, '.', u.table_schema,"
    " '.', u.table_name) AS target, u.column_name AS field"
    " FROM `{schema}.INFORMATION_SCHEMA.KEY_COLUMN_USAGE` AS k"
    " JOIN `{schema}.INFORMATION_SCHEMA.TABLE_CONSTRAINTS` AS t"
    " ON t.table_name = k.table_name"
    " AND t.constraint_name = k.constraint_name"
    " LEFT JOIN `{schema}.INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE` AS u"
    " ON t.constraint_type = 'FOREIGN KEY'"
    " AND u.constraint_name = k.constraint_name"
    " ORDER BY k.table_name, k.constraint_name, k.ordinal_position"
)
POLICIES = (
    "SELECT DISTINCT table_name"
    " FROM `{schema}.INFORMATION_SCHEMA.ROW_ACCESS_POLICIES`"
)
STORAGE = (
    "SELECT total_rows, storage_last_modified_time"
    " FROM `{project}.region-{region}.INFORMATION_SCHEMA.TABLE_STORAGE`"
    " WHERE table_schema = '{dataset}' AND table_name = '{table}'"
)
DISTINCT = (
    "SELECT DISTINCT CAST({column} AS STRING) AS value FROM `{table}`"
    " WHERE {column} IS NOT NULL LIMIT {count}"
)
UNIQUE = "SELECT COUNT(DISTINCT {column}) = COUNT(*) AS holds FROM `{table}`"
CONTAINED = (
    "SELECT COUNT(*) AS total, COUNTIF(p.value IS NOT NULL) AS found"
    " FROM (SELECT {column} AS value FROM `{table}`"
    " TABLESAMPLE SYSTEM ({sample} PERCENT) WHERE {column} IS NOT NULL) AS c"
    " LEFT JOIN (SELECT DISTINCT {field} AS value FROM `{target}`) AS p"
    " USING (value)"
)
JOBS = (
    "SELECT query, creation_time"
    " FROM `{project}.region-{region}.INFORMATION_SCHEMA.JOBS`"
    " WHERE creation_time >="
    " TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {days} DAY)"
    " AND job_type = 'QUERY' AND state = 'DONE'"
    " AND error_result IS NULL AND statement_type = 'SELECT'"
    " ORDER BY creation_time DESC LIMIT {cap}"
)
CAP = 5000
LIMITS = values.Limits()
# A sample reads this many columns of one table in one query, so the
# table is billed once per batch rather than once per column.
BATCH = 50
DRAW = (
    "SELECT '{name}' AS name, value FROM (SELECT DISTINCT {column} AS value"
    " FROM `{table}` WHERE {column} IS NOT NULL"
    " AND LENGTH({column}) <= {longest} ORDER BY value LIMIT {limit})"
)
AGE = (
    "SELECT TIMESTAMP_DIFF(CURRENT_TIMESTAMP(),"
    " TIMESTAMP(MAX({column})), SECOND) AS age FROM `{table}`"
)

Records = list[dict[str, Any]]

# The Client protocol states its contract in docstrings, so its stubs
# document returns that their bodies cannot show.
# pylint: disable=redundant-returns-doc


@dataclasses.dataclass(frozen=True, slots=True)
class Result:
    """What one BigQuery job reported.

    Attributes:
        job: The job identifier, if the platform gave one.
        bytes: Bytes the job processed, or would process when dry.
        columns: Column names of the result.
        rows: Result rows; empty for a dry run.
        billed: Bytes the job billed; 0 for a dry run or a cached
            result.
    """

    job: str | None = None
    bytes: int = 0
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Any, ...], ...] = ()
    billed: int = 0

    def records(self) -> Records:
        """Pairs every row with the column names.

        Returns:
            One mapping from column name to value per row.
        """
        return [dict(zip(self.columns, row)) for row in self.rows]


class Client(Protocol):
    """The BigQuery calls a Bigquery source makes.

    Cloud adapts the google-cloud-bigquery client to this protocol, so
    a fake can stand in for it in tests.
    """

    def plan(self, statement: str, limits: values.Limits) -> Result:
        """Dry-runs a statement through jobs.query without running it.

        Args:
            statement: The SQL to validate.
            limits: The caps; limits.bytes bounds the dry run too.

        Returns:
            The bytes the statement would process.
        """
        ...

    def run(
        self, statement: str, limits: values.Limits | None = None
    ) -> Result:
        """Runs a statement and reads its rows.

        Args:
            statement: The SQL to run.
            limits: Caps on billed bytes and returned rows, or None
                for an uncapped metadata query.

        Returns:
            The job, the bytes it processed and billed, its columns
            and rows.
        """
        ...

    def permits(self, table: str, permission: str) -> bool:
        """Tests whether the client's principal holds a permission.

        Args:
            table: The fully qualified table name.
            permission: The IAM permission, such as PERMISSION.

        Returns:
            True when the permission is granted on the table.
        """
        ...

    def locate(self, dataset: str) -> str:
        """Finds where a dataset is stored.

        Args:
            dataset: The dataset as "project.dataset".

        Returns:
            The location, such as "US" or "europe-west2".
        """
        ...


class Cloud:
    """Adapts a google-cloud-bigquery client to the Client protocol.

    Dry runs and statements both go through jobs.query, which the
    bigquery.readonly scope accepts and jobs.insert does not.

    Attributes:
        client: A google.cloud.bigquery.Client.
        config: The google.cloud.bigquery.QueryJobConfig class.
    """

    def __init__(self, client: Any, config: Callable[..., Any]) -> None:
        """Wraps a client.

        Args:
            client: A google.cloud.bigquery.Client.
            config: Builds a QueryJobConfig from keyword options.
        """
        self.client = client
        self.config = config

    def plan(self, statement: str, limits: values.Limits) -> Result:
        """Dry-runs a statement through jobs.query without running it.

        Args:
            statement: The SQL to validate.
            limits: The caps; limits.bytes bounds the dry run too.

        Returns:
            The bytes the statement would process.
        """
        config = self.config(
            dry_run=True,
            use_query_cache=False,
            maximum_bytes_billed=limits.bytes,
        )
        job = self.client.query(
            statement, job_config=config, api_method="QUERY"
        )
        return Result(
            job=job.job_id, bytes=int(job.total_bytes_processed or 0)
        )

    def run(
        self, statement: str, limits: values.Limits | None = None
    ) -> Result:
        """Runs a statement through jobs.query and reads its rows.

        Args:
            statement: The SQL to run.
            limits: Caps on billed bytes and returned rows, or None
                for an uncapped metadata query.

        Returns:
            The job, the bytes it processed and billed, its columns
            and rows.
        """
        if limits is None:
            config, count = self.config(), None
        else:
            config = self.config(maximum_bytes_billed=limits.bytes)
            count = limits.rows
        job = self.client.query(
            statement, job_config=config, api_method="QUERY"
        )
        rows = job.result(max_results=count)
        found = tuple(tuple(row.values()) for row in rows)
        return Result(
            job=job.job_id,
            bytes=int(job.total_bytes_processed or 0),
            columns=tuple(field.name for field in rows.schema),
            rows=found,
            billed=int(job.total_bytes_billed or 0),
        )

    def permits(self, table: str, permission: str) -> bool:
        """Calls tables.testIamPermissions for one permission.

        Args:
            table: The fully qualified table name.
            permission: The IAM permission.

        Returns:
            True when the permission is granted on the table.
        """
        granted = self.client.test_iam_permissions(table, [permission])
        return permission in granted.get("permissions", [])

    def locate(self, dataset: str) -> str:
        """Reads a dataset's location from its metadata.

        Args:
            dataset: The dataset as "project.dataset".

        Returns:
            The location, such as "US".
        """
        return str(self.client.get_dataset(dataset).location)


def reach(credentials: Any, project: str) -> Client:
    """Builds a Client from a caller's Google credentials.

    Args:
        credentials: google.auth credentials for the caller.
        project: The project that runs and pays for jobs.

    Returns:
        A Cloud wrapping a google-cloud-bigquery client.
    """
    # The library loads here, so that importing this module and testing
    # it with a fake client never touch the cloud library or a login.
    bigquery = importlib.import_module("google.cloud.bigquery")
    client = bigquery.Client(project=project, credentials=credentials)
    return Cloud(client, bigquery.QueryJobConfig)


def plain(name: str) -> bool:
    """Reports whether a name may safely appear in SQL text.

    Args:
        name: A table or column name.

    Returns:
        True when it is not empty and holds no quote, backslash
        or line break that could escape its place in the SQL.
    """
    return bool(name) and not any(mark in name for mark in FORBIDDEN)


def check(name: str) -> str:
    """Admits a configured or surveyed name into SQL text.

    Args:
        name: A project, dataset, table or column name.

    Returns:
        The name, unchanged.

    Raises:
        errors.Invalid: The name is empty or holds a quote, backslash
            or line break that could escape its place in the SQL.
    """
    if not plain(name):
        raise errors.Invalid(f"{name!r} cannot appear in SQL")
    return name


def opening(statement: str) -> str:
    """Reads the first keyword of a statement, past any comments.

    Args:
        statement: The SQL.

    Returns:
        The first keyword in upper case, or "" when there is none.
    """
    found = KEYWORD.match(COMMENTS.sub(" ", statement))
    return found.group(1).upper() if found else ""


def refused(error: Exception) -> bool:
    """Reports whether a platform error refuses a write or a cap.

    Args:
        error: A google-api-core exception.

    Returns:
        True when the message names the scope, a forbidden statement
        or the billed-bytes limit.
    """
    message = str(error).lower()
    return any(word in message for word in REFUSALS)


def fault(error: Exception) -> errors.Error:
    """Maps a platform error onto the Groundwork exception family.

    Args:
        error: A google-api-core exception from a job.

    Returns:
        Breach for a refused write or byte cap, Drift for a missing
        table, Denial for a refused caller, and Invalid otherwise.
    """
    if isinstance(error, exceptions.NotFound):
        return errors.Drift(str(error))
    if refused(error):
        return errors.Breach(str(error))
    if isinstance(error, (exceptions.Forbidden, exceptions.Unauthorized)):
        return errors.Denial(str(error))
    return errors.Invalid(str(error))


def describe(option: object) -> str:
    """Reads a description from a TABLE_OPTIONS option value.

    Args:
        option: The option value, a quoted string literal.

    Returns:
        The unquoted description.
    """
    text = str(option or "")
    try:
        found = json.loads(text)
    except ValueError:
        return text
    return found if isinstance(found, str) else text


def classify(kind: object) -> str:
    """Maps a TABLES table_type onto an asset kind.

    Args:
        kind: The table type, such as "BASE TABLE" or "VIEW".

    Returns:
        "view" for views and materialized views, else "table".
    """
    return dict(KINDS).get(str(kind), "table")


def pair(rows: Records) -> list[values.Reference]:
    """Pairs the columns of foreign keys with the columns they cite.

    Args:
        rows: KEYS rows of one table's foreign key constraints.

    Returns:
        The references. Columns of a composite key pair in order.
    """
    groups: dict[str, tuple[list[str], list[tuple[str, str]]]] = {}
    for row in rows:
        own, cited = groups.setdefault(str(row["constraint_name"]), ([], []))
        if row["column_name"] not in own:
            own.append(str(row["column_name"]))
        target = (str(row["target"]), str(row["field"]))
        if row["field"] is not None and target not in cited:
            cited.append(target)
    return [
        values.Reference(column=column, target=target, field=field)
        for own, cited in groups.values()
        for column, (target, field) in zip(own, cited)
    ]


class Bigquery:
    """A BigQuery source bound to some datasets of one project.

    Attributes:
        name: The configured source name.
        client: The Client used for surveys and profiles.
        project: The project that holds the datasets and runs jobs.
        datasets: The bound dataset names.
        connect: Builds a Client from a caller's credentials.
        cap: The most queries history returns.
    """

    def __init__(
        self,
        name: str,
        client: Client,
        project: str,
        datasets: Sequence[str],
        connect: Callable[[Any, str], Client] = reach,
        cap: int = CAP,
    ) -> None:
        """Binds the source to its datasets.

        Args:
            name: The configured source name.
            client: The Client used for surveys and profiles.
            project: The project that holds the datasets.
            datasets: The dataset names to survey.
            connect: Builds a Client from a caller's credentials.
            cap: The most queries history returns.
        """
        self.name = name
        self.client = client
        self.project = project
        self.datasets = tuple(datasets)
        self.connect = connect
        self.cap = cap

    def survey(self) -> list[values.Asset]:
        """Reads every table and view in the bound datasets.

        Returns:
            The assets, ordered by dataset and table name.
        """
        assets: list[values.Asset] = []
        for dataset in self.datasets:
            assets.extend(self.read(dataset))
        return assets

    def fetch(self, template: str, dataset: str) -> Records:
        """Runs one INFORMATION_SCHEMA query on a dataset.

        Args:
            template: The SQL, with a {schema} placeholder.
            dataset: The dataset name.

        Returns:
            The rows as mappings.
        """
        schema = check(f"{self.project}.{dataset}")
        return self.client.run(template.format(schema=schema)).records()

    def read(self, dataset: str) -> list[values.Asset]:
        """Reads the tables of one dataset.

        A column with a policy tag is sensitive; a table with a row
        access policy is restricted.

        Args:
            dataset: The dataset name.

        Returns:
            The dataset's assets, ordered by table name.
        """
        options = {
            row["table_name"]: describe(row["option_value"])
            for row in self.fetch(OPTIONS, dataset)
        }
        policies = {row["table_name"] for row in self.fetch(POLICIES, dataset)}
        columns = self.columns(dataset)
        keys = self.fetch(KEYS, dataset)
        assets = []
        for row in self.fetch(TABLES, dataset):
            table = row["table_name"]
            own = [key for key in keys if key["table_name"] == table]
            primary = {
                key["column_name"]
                for key in own
                if key["constraint_type"] == "PRIMARY KEY"
            }
            foreign = [
                key for key in own if key["constraint_type"] == "FOREIGN KEY"
            ]
            created = row["creation_time"]
            assets.append(
                values.Asset(
                    source=self.name,
                    name=f"{self.project}.{dataset}.{table}",
                    kind=classify(row["table_type"]),
                    columns=tuple(
                        dataclasses.replace(column, key=column.name in primary)
                        for column in columns.get(table, [])
                    ),
                    description=options.get(table, ""),
                    references=tuple(pair(foreign)),
                    created=(
                        created
                        if isinstance(created, datetime.datetime)
                        else None
                    ),
                    restricted=table in policies,
                )
            )
        return assets

    def columns(self, dataset: str) -> dict[str, list[values.Column]]:
        """Reads the columns and nested fields of a dataset's tables.

        Args:
            dataset: The dataset name.

        Returns:
            For each table name, its columns in ordinal order, each
            followed by its nested fields in path order.
        """
        paths: dict[tuple[str, str], Records] = {}
        for row in self.fetch(PATHS, dataset):
            key = (row["table_name"], row["column_name"])
            paths.setdefault(key, []).append(row)
        tables: dict[str, list[values.Column]] = {}
        for row in self.fetch(COLUMNS, dataset):
            table, column = row["table_name"], row["column_name"]
            fields = paths.get((table, column), [])
            top = [path for path in fields if path["field_path"] == column]
            if not top:
                top = [{"field_path": column, "data_type": row["data_type"]}]
            for path in top + [path for path in fields if path not in top]:
                tables.setdefault(table, []).append(
                    values.Column(
                        name=str(path["field_path"]),
                        kind=str(path["data_type"]),
                        description=str(path.get("description") or ""),
                        sensitive=bool(path.get("policy_tags")),
                    )
                )
        return tables

    def check(self, statement: str) -> bool:
        """Reports whether a normalized statement's names all resolve.

        Every ? placeholder left by literal normalization becomes
        NULL, and the result is dry-run through jobs.query with the
        constructor's read-only client. Nothing is ever executed.

        Args:
            statement: SQL whose literals are ? placeholders.

        Returns:
            True when the dry run succeeds; False when BigQuery calls
            the query invalid or a table or column is not found.

        Raises:
            errors.Breach: BigQuery refused it as a write or over cap.
            errors.Denial: BigQuery denied the build or server client.
        """
        try:
            self.client.plan(PLACEHOLDER.sub("NULL", statement), LIMITS)
        except (exceptions.BadRequest, exceptions.NotFound) as error:
            if refused(error):
                raise errors.Breach(str(error)) from error
            return False
        except (exceptions.Forbidden, exceptions.Unauthorized) as error:
            if refused(error):
                raise errors.Breach(str(error)) from error
            raise errors.Denial(str(error)) from error
        return True

    def history(self, days: int) -> tuple[str, ...]:
        """Reads the text of recent successful SELECT jobs.

        History holds other users' queries, raw and with their
        literals, so it must be opt-in, and it needs project-level job
        listing permission (bigquery.jobs.listAll). It runs with the
        build or server client given to the constructor, never a
        caller's. Jobs come from the JOBS view of each region that
        holds a bound dataset.

        Args:
            days: How many days back to read; at least one.

        Returns:
            Query texts, newest first, at most cap of them.

        Raises:
            errors.Invalid: days is not a positive whole number.
        """
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise errors.Invalid(f"history needs whole days, not {days!r}")
        regions = sorted(
            {
                self.client.locate(f"{self.project}.{dataset}").lower()
                for dataset in self.datasets
            }
        )
        found: Records = []
        for region in regions:
            statement = JOBS.format(
                project=check(self.project),
                region=check(region),
                days=days,
                cap=self.cap,
            )
            found.extend(self.client.run(statement).records())
        found.sort(key=lambda row: row["creation_time"], reverse=True)
        return tuple(str(row["query"]) for row in found[: self.cap])

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Hashes the asset's identity, structure and meaning.

        Args:
            asset: An asset returned by survey.

        Returns:
            The asset's fingerprint.
        """
        return fingerprints.fingerprint(asset)

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Reads storage statistics and re-checks the asserted claims.

        A restricted table reports no row count, and value lists are
        never read from a restricted table or a sensitive column.

        Args:
            asset: The table to profile.
            claims: The claims to re-check.

        Returns:
            The row count, last write time and the broken claims.
        """
        project, dataset, table = asset.name.rsplit(".", 2)
        region = self.client.locate(f"{project}.{dataset}").lower()
        statement = STORAGE.format(
            project=check(project),
            region=check(region),
            dataset=check(dataset),
            table=check(table),
        )
        found = self.client.run(statement).records()
        first = found[0] if found else {}
        total = first.get("total_rows")
        modified = first.get("storage_last_modified_time")
        broken = tuple(
            claim for claim in claims if not self.holds(asset, claim)
        )
        return values.Profile(
            rows=None if asset.restricted or total is None else int(total),
            modified=modified,
            broken=broken,
        )

    def holds(self, asset: values.Asset, claim: values.Claim) -> bool:
        """Rules whether one claim still holds.

        Args:
            asset: The table the claim is about.
            claim: The claim.

        Returns:
            True when the claim holds or may not be checked.

        Raises:
            errors.Invalid: The claim names an unknown column or kind.
        """
        named = {column.name: column for column in asset.columns}
        if claim.column not in named:
            raise errors.Invalid(f"{asset.name} has no {claim.column!r}")
        column = f"`{check(claim.column)}`"
        table = check(asset.name)
        if claim.kind == "values":
            if asset.restricted or named[claim.column].sensitive:
                return True
            statement = DISTINCT.format(
                column=column, table=table, count=len(claim.expected) + 1
            )
            found = {
                row["value"] for row in self.client.run(statement).records()
            }
            return found == set(claim.expected)
        if claim.kind == "unique":
            statement = UNIQUE.format(column=column, table=table)
            return bool(self.client.run(statement).records()[0]["holds"])
        if claim.kind == "containment":
            return self.contained(column, table, claim)
        if claim.kind == "freshness":
            statement = AGE.format(column=column, table=table)
            age = self.client.run(statement).records()[0]["age"]
            limit = freshness.limit(claim).total_seconds()
            return age is not None and age <= limit
        raise errors.Invalid(f"unknown claim kind {claim.kind!r}")

    def contained(self, column: str, table: str, claim: values.Claim) -> bool:
        """Rules whether a sample of a column appears in its target.

        Args:
            column: The quoted child column.
            table: The child table's qualified name.
            claim: A containment claim whose expected value is the
                target as ("table", "column") or ("table.column",).

        Returns:
            True when at least 95% of the sampled values are found.

        Raises:
            errors.Invalid: The claim does not name a target column.
        """
        if len(claim.expected) == 2:
            target, field = claim.expected
        elif len(claim.expected) == 1 and "." in claim.expected[0]:
            target, field = claim.expected[0].rsplit(".", 1)
        else:
            raise errors.Invalid(f"containment {claim.column!r} has no target")
        statement = CONTAINED.format(
            column=column,
            table=table,
            sample=SAMPLE,
            field=f"`{check(field)}`",
            target=check(target),
        )
        row = self.client.run(statement).records()[0]
        total, found = int(row["total"] or 0), int(row["found"] or 0)
        return total == 0 or found >= CONTAINMENT * total

    def samples(self, asset: values.Asset, limit: int) -> dict[str, list[str]]:
        """Reads the distinct short values of each STRING column.

        Up to BATCH columns of the table are read in one query, a
        UNION ALL of one bounded DISTINCT per column, so the table is
        billed once per batch, with the source's own byte cap, LIMITS,
        set as maximum_bytes_billed. Each column gives at most limit
        values of at most texts.LONGEST characters, the first in sort
        order, so an unchanged table gives the same values. It runs
        with the build or server client given to the constructor,
        never a caller's. Sensitive columns, nested fields and any
        name that cannot appear in SQL are skipped, and a restricted
        table is not read at all.

        Args:
            asset: The table or view to sample.
            limit: The most distinct values read per column.

        Returns:
            The sorted values of each column that holds any, by its
            name; empty for a restricted asset.

        Raises:
            errors.Breach: A batch would bill more than the byte cap.
            errors.Denial: BigQuery denied the build client.
            errors.Drift: The table no longer exists.
            errors.Invalid: BigQuery rejected a batch otherwise.
        """
        if asset.restricted:
            return {}
        names = [
            column.name
            for column in asset.columns
            if column.kind.upper() == "STRING"
            and not column.sensitive
            and "." not in column.name
            and plain(column.name)
        ]
        table = check(asset.name)
        found: dict[str, set[str]] = {}
        for start in range(0, len(names), BATCH):
            batch = names[start : start + BATCH]
            statement = " UNION ALL ".join(
                DRAW.format(
                    name=name,
                    column=f"`{name}`",
                    table=table,
                    longest=texts.LONGEST,
                    limit=int(limit),
                )
                for name in batch
            )
            bounds = dataclasses.replace(LIMITS, rows=len(batch) * int(limit))
            try:
                rows = self.client.run(statement, bounds).records()
            except FAULTS as error:
                raise fault(error) from error
            for row in rows:
                value = row["value"]
                if isinstance(value, str) and len(value) <= texts.LONGEST:
                    found.setdefault(str(row["name"]), set()).add(value)
        return {
            name: sorted(found[name])[: int(limit)]
            for name in names
            if name in found
        }

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Asks BigQuery whether the caller may read a table's rows.

        Args:
            asset: The table in question.
            credentials: The caller's Google credentials.

        Returns:
            True when tables.testIamPermissions grants getData.
        """
        try:
            client = self.connect(credentials, self.project)
            return client.permits(asset.name, PERMISSION)
        except (
            exceptions.Forbidden,
            exceptions.Unauthorized,
            exceptions.NotFound,
        ):
            return False

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Runs a caller's query with the caller's credentials.

        The platform is the security boundary: callers' credentials
        carry only the bigquery.readonly scope, so Google refuses any
        write, and that refusal is reported as a breach. Before any
        call, a courtesy check refuses statements whose first keyword
        is not SELECT or WITH; it gives a quicker, clearer error but
        is not what prevents writes. A dry run through jobs.query
        then estimates the bytes, and the job runs only when the
        estimate fits limits.bytes, with maximum_bytes_billed set.

        Args:
            statement: The SQL.
            credentials: The caller's Google credentials.
            limits: The caps the call must obey.

        Returns:
            The receipt, with at most limits.rows rows and the bytes
            the job billed.

        Raises:
            errors.Breach: The statement does not open with SELECT or
                WITH, would bill more than the byte cap, or BigQuery
                refused it as a write under the read-only scope.
            errors.Denial: BigQuery denied the caller read access.
            errors.Drift: A table the statement names no longer exists.
            errors.Invalid: BigQuery rejected the statement otherwise.
        """
        keyword = opening(statement)
        if keyword not in READS:
            raise errors.Breach("only SELECT or WITH statements may run")
        client = self.connect(credentials, self.project)
        try:
            plan = client.plan(statement, limits)
            if plan.bytes > limits.bytes:
                raise errors.Breach(f"{plan.bytes} bytes exceeds the cap")
            result = client.run(statement, limits)
        except FAULTS as error:
            raise fault(error) from error
        return values.Receipt(
            source=self.name,
            statement=statement,
            job=result.job,
            bytes=result.bytes,
            columns=result.columns,
            rows=result.rows[: limits.rows],
            billed=result.billed,
        )
