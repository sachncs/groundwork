# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the BigQuery source, on a fake Client."""

import dataclasses
import datetime
import types
from collections.abc import Sequence
from typing import Any

import pytest
from google.api_core import exceptions
from google.auth import credentials as auth

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import bigquery
from tests.conformance import samplers
from tests.conformance import sources
from tests.sources import fakes

CREDENTIALS = object()
CREATED = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
WRITTEN = datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc)
WRITES = (
    "INSERT INTO acme.sales.orders VALUES (1)",
    "DELETE FROM acme.sales.orders WHERE TRUE",
    "MERGE acme.sales.orders USING acme.sales.lines ON FALSE",
    "CREATE TABLE acme.sales.copy AS SELECT 1 AS id",
    "UPDATE acme.sales.orders SET amount = 0 WHERE TRUE",
    "DROP TABLE acme.sales.orders",
)


def answer(names: str, *rows: tuple[Any, ...]) -> bigquery.Result:
    """Builds a canned result.

    Args:
        names: The column names, separated by spaces.
        *rows: The rows.

    Returns:
        The result.
    """
    return bigquery.Result(job="job", columns=tuple(names.split()), rows=rows)


def schema(policy: bool = True, extra: bool = False) -> dict[str, Any]:
    """Builds INFORMATION_SCHEMA answers for the dataset acme.sales.

    Args:
        policy: Whether customers has a row access policy.
        extra: Whether orders has an added column, note.

    Returns:
        Results keyed by a fragment of the SQL they answer.
    """
    columns = [
        ("orders", "id", "INT64"),
        ("orders", "customer", "INT64"),
        ("orders", "ship", "STRUCT<city STRING>"),
        ("orders", "amount", "NUMERIC"),
        ("customers", "id", "INT64"),
        ("customers", "email", "STRING"),
    ]
    if extra:
        columns.append(("orders", "note", "STRING"))
    names = "table_name column_name field_path data_type description"
    return {
        "INFORMATION_SCHEMA.TABLES`": answer(
            "table_name table_type creation_time",
            ("customers", "BASE TABLE", CREATED),
            ("orders", "BASE TABLE", CREATED),
            ("summary", "VIEW", None),
        ),
        "TABLE_OPTIONS": answer(
            "table_name option_value", ("orders", '"All orders"')
        ),
        "INFORMATION_SCHEMA.COLUMNS`": answer(
            "table_name column_name data_type", *columns
        ),
        "COLUMN_FIELD_PATHS": answer(
            f"{names} policy_tags",
            ("orders", "id", "id", "INT64", "Order id", []),
            ("orders", "ship", "ship", "STRUCT<city STRING>", "", []),
            ("orders", "ship", "ship.city", "STRING", "City", []),
            ("customers", "email", "email", "STRING", "", ["tags/pii"]),
        ),
        "KEY_COLUMN_USAGE": answer(
            "table_name column_name constraint_name constraint_type"
            " target field",
            ("customers", "id", "pk", "PRIMARY KEY", None, None),
            ("orders", "id", "pk", "PRIMARY KEY", None, None),
            (
                "orders",
                "customer",
                "fk",
                "FOREIGN KEY",
                "acme.sales.customers",
                "id",
            ),
        ),
        "ROW_ACCESS_POLICIES": answer(
            "table_name", *([("customers",)] if policy else [])
        ),
        "TABLE_STORAGE": answer(
            "total_rows storage_last_modified_time", (42, WRITTEN)
        ),
    }


class Fake:
    """A BigQuery Client that answers from canned results.

    Dry runs report a fixed byte estimate and record their limits.

    Attributes:
        answers: Results keyed by a fragment of the SQL they answer.
        size: The bytes every dry run reports.
        failure: An exception every call raises, if any.
        plans: Every statement dry-run, with its limits.
        runs: Every statement run, with its limits.
        checks: Every permission tested, with its table.
        regions: Dataset locations; any other dataset is in the US.
    """

    def __init__(
        self,
        answers: dict[str, bigquery.Result] | None = None,
        size: int = 10,
        failure: Exception | None = None,
    ) -> None:
        """Prepares the fake.

        Args:
            answers: Results keyed by a fragment of the SQL.
            size: The bytes every dry run reports.
            failure: An exception every call raises, if any.
        """
        self.answers = answers or {}
        self.size = size
        self.failure = failure
        self.plans: list[tuple[str, values.Limits]] = []
        self.runs: list[tuple[str, values.Limits | None]] = []
        self.checks: list[tuple[str, str]] = []
        self.regions: dict[str, str] = {}

    def plan(self, statement: str, limits: values.Limits) -> bigquery.Result:
        """Reports the configured byte estimate.

        Args:
            statement: The SQL.
            limits: The caps passed by the source.

        Returns:
            The dry-run result.

        Raises:
            Exception: The configured failure.
        """
        if self.failure:
            raise self.failure
        self.plans.append((statement, limits))
        return bigquery.Result(bytes=self.size)

    def run(
        self, statement: str, limits: values.Limits | None = None
    ) -> bigquery.Result:
        """Answers with the first result whose fragment matches.

        Args:
            statement: The SQL.
            limits: The caps passed by the source.

        Returns:
            The canned result, or an empty one.

        Raises:
            Exception: The configured failure.
        """
        if self.failure:
            raise self.failure
        self.runs.append((statement, limits))
        for fragment, result in self.answers.items():
            if fragment in statement:
                return result
        return bigquery.Result()

    def permits(self, table: str, permission: str) -> bool:
        """Grants every permission unless a failure is configured.

        Args:
            table: The table name.
            permission: The permission.

        Returns:
            True.

        Raises:
            Exception: The configured failure.
        """
        if self.failure:
            raise self.failure
        self.checks.append((table, permission))
        return True

    def locate(self, dataset: str) -> str:
        """Places a dataset in its configured region.

        Args:
            dataset: The dataset.

        Returns:
            The configured region, or "US".
        """
        return self.regions.get(dataset, "US")


def source(fake: Fake, caller: Fake | None = None) -> bigquery.Bigquery:
    """Builds a source on fakes.

    Args:
        fake: The client for surveys and profiles.
        caller: The client the caller's credentials connect to; the
            survey client when None.

    Returns:
        The source, bound to acme.sales.
    """

    def connect(credentials: object, project: str) -> bigquery.Client:
        """Checks the credentials and returns the caller's client.

        Args:
            credentials: The caller's credentials.
            project: The project.

        Returns:
            The caller's client.
        """
        assert credentials is CREDENTIALS
        assert project == "acme"
        return caller or fake

    return bigquery.Bigquery("warehouse", fake, "acme", ["sales"], connect)


def asset(name: str, assets: Sequence[values.Asset]) -> values.Asset:
    """Finds a surveyed asset by its table name.

    Args:
        name: The table name.
        assets: The surveyed assets.

    Returns:
        The asset.
    """
    return next(found for found in assets if found.name.endswith(name))


def test_conformance() -> None:
    """The BigQuery source honours the Source contract."""
    sources.verify(source(Fake(schema())), CREDENTIALS, list(WRITES))


def test_survey() -> None:
    """Survey reads tables, columns, nested fields, keys and kinds."""
    assets = source(Fake(schema())).survey()
    assert [found.name for found in assets] == [
        "acme.sales.customers",
        "acme.sales.orders",
        "acme.sales.summary",
    ]
    orders = asset("orders", assets)
    assert [column.name for column in orders.columns] == [
        "id",
        "customer",
        "ship",
        "ship.city",
        "amount",
    ]
    assert orders.columns[0] == values.Column(
        name="id", kind="INT64", description="Order id", key=True
    )
    assert orders.columns[3].description == "City"
    assert orders.description == "All orders"
    assert orders.created == CREATED
    assert orders.references == (
        values.Reference("customer", "acme.sales.customers", "id"),
    )
    assert asset("summary", assets).kind == "view"
    assert asset("summary", assets).created is None


def test_sensitive() -> None:
    """A policy tag marks a column sensitive; a policy restricts."""
    assets = source(Fake(schema())).survey()
    customers = asset("customers", assets)
    assert customers.restricted
    assert [column.sensitive for column in customers.columns] == [
        False,
        True,
    ]
    assert not asset("orders", assets).restricted
    opened = source(Fake(schema(policy=False))).survey()
    assert not asset("customers", opened).restricted


def test_fingerprint() -> None:
    """Adding a column or a description changes the fingerprint."""
    subject = source(Fake(schema()))
    orders = asset("orders", subject.survey())
    first = subject.fingerprint(orders)
    grown = source(Fake(schema(extra=True)))
    second = grown.fingerprint(asset("orders", grown.survey()))
    assert first.structure != second.structure
    assert first.identity == second.identity
    answers = schema()
    answers["TABLE_OPTIONS"] = answer(
        "table_name option_value", ("orders", '"Every order"')
    )
    described = source(Fake(answers))
    third = described.fingerprint(asset("orders", described.survey()))
    assert first.meaning != third.meaning
    assert first.structure == third.structure


def test_pairs() -> None:
    """Composite foreign keys pair their columns in order."""
    rows = answer(
        "table_name column_name constraint_name constraint_type target field",
        ("lines", "order", "fk", "FOREIGN KEY", "acme.sales.orders", "id"),
        ("lines", "order", "fk", "FOREIGN KEY", "acme.sales.orders", "day"),
        ("lines", "day", "fk", "FOREIGN KEY", "acme.sales.orders", "id"),
        ("lines", "day", "fk", "FOREIGN KEY", "acme.sales.orders", "day"),
    ).records()
    assert bigquery.pair(rows) == [
        values.Reference("order", "acme.sales.orders", "id"),
        values.Reference("day", "acme.sales.orders", "day"),
    ]


def test_helpers() -> None:
    """Names are vetted, options unquoted and table types mapped."""
    assert bigquery.check("acme.sales") == "acme.sales"
    for name in ("", "a`b", "a'b", "a\nb"):
        with pytest.raises(errors.Invalid):
            bigquery.check(name)
    assert bigquery.describe('"Orders"') == "Orders"
    assert bigquery.describe("plain") == "plain"
    assert bigquery.describe("12") == "12"
    assert bigquery.describe(None) == ""
    assert bigquery.classify("MATERIALIZED VIEW") == "view"
    assert bigquery.classify("SNAPSHOT") == "table"


def claims(*claim: values.Claim) -> list[values.Claim]:
    """Lists claims, for readability at the call site.

    Args:
        *claim: The claims.

    Returns:
        The claims as a list.
    """
    return list(claim)


def profile(
    extra: dict[str, bigquery.Result],
    claim: values.Claim,
    restricted: bool = False,
) -> tuple[values.Profile, Fake]:
    """Profiles the orders table with one claim.

    Args:
        extra: Results added to the schema answers.
        claim: The claim to re-check.
        restricted: Whether orders is treated as restricted.

    Returns:
        The profile and the fake that answered it.
    """
    fake = Fake(schema() | extra)
    subject = source(fake)
    orders = asset("orders", subject.survey())
    orders = dataclasses.replace(orders, restricted=restricted)
    return subject.profile(orders, claims(claim)), fake


def test_storage() -> None:
    """Profile reads TABLE_STORAGE in the dataset's region."""
    claim = values.Claim(kind="unique", column="id")
    held = {"AS holds": answer("holds", (True,))}
    result, fake = profile(held, claim)
    assert result.rows == 42
    assert result.modified == WRITTEN
    assert not result.broken
    storage = [run for run, _ in fake.runs if "TABLE_STORAGE" in run]
    assert "`acme.region-us.INFORMATION_SCHEMA.TABLE_STORAGE`" in storage[0]
    assert "table_name = 'orders'" in storage[0]
    hidden, _ = profile(held, claim, restricted=True)
    assert hidden.rows is None


def test_unknown() -> None:
    """A missing storage row gives no count."""
    fake = Fake(schema() | {"TABLE_STORAGE": answer("total_rows")})
    subject = source(fake)
    orders = asset("orders", subject.survey())
    assert subject.profile(orders, []).rows is None


def test_values() -> None:
    """A values claim breaks when the distinct values differ."""
    claim = values.Claim(kind="values", column="amount", expected=("1", "2"))
    same = {"SELECT DISTINCT": answer("value", ("1",), ("2",))}
    assert not profile(same, claim)[0].broken
    more = {"SELECT DISTINCT": answer("value", ("1",), ("2",), ("3",))}
    result, fake = profile(more, claim)
    assert result.broken == (claim,)
    distinct = [run for run, _ in fake.runs if "CAST(" in run]
    assert "LIMIT 3" in distinct[0]
    assert "`amount`" in distinct[0]


def test_withheld() -> None:
    """Value lists are never read from restricted or sensitive data."""
    claim = values.Claim(kind="values", column="amount", expected=("1",))
    result, fake = profile({}, claim, restricted=True)
    assert not result.broken
    assert not [run for run, _ in fake.runs if "CAST(" in run]
    subject = source(Fake(schema()))
    customers = asset("customers", subject.survey())
    email = values.Claim(kind="values", column="email", expected=("a",))
    assert not subject.profile(customers, [email]).broken


def drawn(*rows: tuple[Any, ...]) -> dict[str, bigquery.Result]:
    """Answers the sample query, on top of the survey's answers.

    Args:
        *rows: Each sampled row, as (column, value).

    Returns:
        Results keyed by a fragment of the SQL they answer.
    """
    return schema(policy=False, extra=True) | {
        "AS name, value": answer("name value", *rows)
    }


def test_samples() -> None:
    """A table's STRING columns are sampled, sorted and short."""
    fake = Fake(
        drawn(
            ("note", "b"),
            ("note", "a"),
            ("note", "a"),
            ("note", None),
            ("note", "x" * 61),
            ("ghost", "z"),
        )
    )
    subject = source(fake)
    assets = subject.survey()
    orders = asset("orders", assets)
    assert subject.samples(orders, 5) == {"note": ["a", "b"]}
    statement, limits = fake.runs[-1]
    assert statement == (
        "SELECT 'note' AS name, value FROM (SELECT DISTINCT `note` AS value"
        " FROM `acme.sales.orders` WHERE `note` IS NOT NULL"
        " AND LENGTH(`note`) <= 60 ORDER BY value LIMIT 5)"
    )
    assert limits is not None
    assert (limits.rows, limits.bytes) == (5, bigquery.LIMITS.bytes)
    assert subject.samples(orders, 1) == {"note": ["a"]}
    count = len(fake.runs)
    customers = asset("customers", assets)
    assert not subject.samples(customers, 5)
    shut = dataclasses.replace(orders, restricted=True)
    assert not subject.samples(shut, 5)
    assert len(fake.runs) == count, "nothing to sample reads nothing"
    samplers.verify(subject, assets)


def test_batches() -> None:
    """Many columns are read fifty to a query; odd names never."""
    fake = Fake(drawn(("c0", "v"), ("c50", "w")))
    columns = [values.Column(f"c{index}", "STRING") for index in range(51)]
    wide = values.Asset(
        source="warehouse",
        name="acme.sales.wide",
        kind="table",
        columns=(*columns, values.Column("o`dd", "STRING")),
    )
    assert source(fake).samples(wide, 3) == {"c0": ["v"], "c50": ["w"]}
    assert [statement.count(" UNION ALL ") for statement, _ in fake.runs] == [
        49,
        0,
    ]
    assert [bounds.rows for _, bounds in fake.runs if bounds] == [150, 3]
    assert not any("o`dd" in statement for statement, _ in fake.runs)


def test_unsampled() -> None:
    """A sample BigQuery refuses is a Groundwork error."""
    orders = asset("orders", source(Fake(drawn())).survey())
    for failure, kind in (
        (fakes.create(exceptions.NotFound, "Not found: Table"), errors.Drift),
        (fakes.create(exceptions.Forbidden, "Access Denied"), errors.Denial),
        (
            fakes.create(exceptions.BadRequest, "bytesBilledLimitExceeded"),
            errors.Breach,
        ),
    ):
        with pytest.raises(kind):
            source(Fake(failure=failure)).samples(orders, 5)


def test_unique() -> None:
    """A unique claim breaks when COUNT(DISTINCT) differs from COUNT."""
    claim = values.Claim(kind="unique", column="id")
    held = {"AS holds": answer("holds", (True,))}
    assert not profile(held, claim)[0].broken
    lost = {"AS holds": answer("holds", (False,))}
    result, fake = profile(lost, claim)
    assert result.broken == (claim,)
    unique = [run for run, _ in fake.runs if "AS holds" in run]
    assert "COUNT(DISTINCT `id`) = COUNT(*)" in unique[0]


def test_containment() -> None:
    """Containment needs 95% of a sample of the child in the parent."""
    claim = values.Claim(
        kind="containment",
        column="customer",
        expected=("acme.sales.customers", "id"),
    )
    held = {"TABLESAMPLE": answer("total found", (100, 96))}
    result, fake = profile(held, claim)
    assert not result.broken
    sample = [run for run, _ in fake.runs if "TABLESAMPLE" in run][0]
    assert "FROM `acme.sales.customers`" in sample
    assert "SELECT DISTINCT `id` AS value" in sample
    lost = {"TABLESAMPLE": answer("total found", (100, 90))}
    assert profile(lost, claim)[0].broken == (claim,)
    empty = {"TABLESAMPLE": answer("total found", (0, 0))}
    assert not profile(empty, claim)[0].broken
    dotted = dataclasses.replace(claim, expected=("acme.sales.customers.id",))
    assert not profile(held, dotted)[0].broken
    with pytest.raises(errors.Invalid):
        profile(held, dataclasses.replace(claim, expected=("orphan",)))


def test_freshness() -> None:
    """Freshness breaks when the newest value is older than allowed."""
    claim = values.Claim(kind="freshness", column="id", expected=("3600",))
    recent = {"TIMESTAMP_DIFF": answer("age", (60,))}
    assert not profile(recent, claim)[0].broken
    old = {"TIMESTAMP_DIFF": answer("age", (7200,))}
    assert profile(old, claim)[0].broken == (claim,)
    empty = {"TIMESTAMP_DIFF": answer("age", (None,))}
    assert profile(empty, claim)[0].broken == (claim,)


def test_invalid() -> None:
    """Unknown columns and claim kinds are refused."""
    with pytest.raises(errors.Invalid):
        profile({}, values.Claim(kind="unique", column="missing"))
    with pytest.raises(errors.Invalid):
        profile({}, values.Claim(kind="shape", column="id"))


def test_authorize() -> None:
    """Authorize tests getData with the caller's own client."""
    caller = Fake()
    subject = source(Fake(schema()), caller)
    orders = asset("orders", subject.survey())
    assert subject.authorize(orders, CREDENTIALS)
    assert caller.checks == [("acme.sales.orders", "bigquery.tables.getData")]
    for failure in (
        fakes.create(exceptions.Forbidden, "no"),
        fakes.create(exceptions.Unauthorized, "no"),
        fakes.create(exceptions.NotFound, "gone"),
    ):
        denied = source(Fake(schema()), Fake(failure=failure))
        assert not denied.authorize(orders, CREDENTIALS)


def test_writes() -> None:
    """The courtesy check refuses INSERT, DELETE, MERGE and CREATE."""
    caller = Fake()
    subject = source(Fake(), caller)
    hidden = "/* note */ -- totals\n  # more\n DELETE FROM t WHERE TRUE"
    for statement in WRITES + (hidden, "", "-- only a comment"):
        with pytest.raises(errors.Breach):
            subject.query(statement, CREDENTIALS, values.Limits())
    assert not caller.plans
    assert not caller.runs


def test_opening() -> None:
    """The first keyword is read past comments and brackets."""
    assert bigquery.opening("select 1") == "SELECT"
    assert bigquery.opening("/* a */ (WITH t AS (SELECT 1)") == "WITH"
    assert bigquery.opening("# x\n-- y\n\tinsert t") == "INSERT"
    assert bigquery.opening("  ") == ""


def test_scope() -> None:
    """A write the read-only scope refuses is a breach, not a denial."""
    script = "SELECT 1; DELETE FROM acme.sales.orders WHERE TRUE"
    refusals = [
        fakes.create(
            exceptions.Forbidden,
            "Request had insufficient authentication scopes.",
        ),
        fakes.create(
            exceptions.BadRequest,
            "DML statements are not allowed under the read-only scope",
        ),
    ]
    for failure in refusals:
        subject = source(Fake(), Fake(failure=failure))
        with pytest.raises(errors.Breach):
            subject.query(script, CREDENTIALS, values.Limits())


def test_query() -> None:
    """A SELECT runs with the caller's client and capped rows."""
    rows = tuple((number,) for number in range(10))
    billed = dataclasses.replace(answer("id", *rows), billed=640)
    caller = Fake({"SELECT": billed})
    subject = source(Fake(), caller)
    limits = values.Limits(rows=3, bytes=1000)
    receipt = subject.query("SELECT id FROM t", CREDENTIALS, limits)
    assert receipt == values.Receipt(
        source="warehouse",
        statement="SELECT id FROM t",
        job="job",
        columns=("id",),
        rows=((0,), (1,), (2,)),
        billed=640,
    )
    assert caller.plans == [("SELECT id FROM t", limits)]
    assert caller.runs == [("SELECT id FROM t", limits)]


def test_bytes() -> None:
    """An estimate over the byte cap is a breach, and nothing runs."""
    caller = Fake(size=2000)
    subject = source(Fake(), caller)
    limits = values.Limits(bytes=1000)
    with pytest.raises(errors.Breach):
        subject.query(
            "WITH t AS (SELECT 1) SELECT * FROM t", CREDENTIALS, limits
        )
    assert caller.plans[0][1] == limits
    assert not caller.runs


def test_denial() -> None:
    """Platform errors map onto the Groundwork exception family."""
    cases: list[tuple[Exception, type[errors.Error]]] = [
        (
            fakes.create(
                exceptions.Forbidden,
                "Access Denied: Table acme:sales.orders: User does not"
                " have permission to query table acme:sales.orders.",
            ),
            errors.Denial,
        ),
        (fakes.create(exceptions.Unauthorized, "expired"), errors.Denial),
        (fakes.create(exceptions.NotFound, "Not found: Table"), errors.Drift),
        (fakes.create(exceptions.BadRequest, "Syntax error"), errors.Invalid),
        (
            fakes.create(exceptions.BadRequest, "bytesBilledLimitExceeded"),
            errors.Breach,
        ),
    ]
    for failure, expected in cases:
        subject = source(Fake(), Fake(failure=failure))
        with pytest.raises(expected):
            subject.query("SELECT 1", CREDENTIALS, values.Limits())


class Rows:
    """A google RowIterator stand-in.

    Attributes:
        schema: The fields, each with a name.
        rows: The row values.
    """

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        """Prepares the iterator.

        Args:
            rows: The row values.
        """
        self.schema = [types.SimpleNamespace(name="id")]
        self.rows = rows

    def __iter__(self) -> Any:
        """Iterates google Row stand-ins.

        Returns:
            An iterator of objects whose values() gives a row.
        """
        return iter(
            types.SimpleNamespace(values=fakes.Recorder(row).call)
            for row in self.rows
        )


def cloud() -> tuple[bigquery.Cloud, fakes.Recorder, fakes.Recorder]:
    """Builds a Cloud on a google client stand-in.

    Returns:
        The adapter, the query recorder and the result recorder.
    """
    result = fakes.Recorder(Rows([(1,), (2,)]))
    job = types.SimpleNamespace(
        job_id="job",
        total_bytes_processed=512,
        total_bytes_billed=1024,
        result=result.call,
    )
    query = fakes.Recorder(job)
    client = types.SimpleNamespace(
        query=query.call,
        test_iam_permissions=fakes.Recorder(
            {"permissions": ["bigquery.tables.getData"]}
        ).call,
        get_dataset=fakes.Recorder(types.SimpleNamespace(location="EU")).call,
    )
    return bigquery.Cloud(client, dict), query, result


def test_cloud() -> None:
    """Cloud passes the byte cap to the job config and caps rows."""
    adapter, query, result = cloud()
    limits = values.Limits(rows=5, bytes=1234)
    found = adapter.run("SELECT 1", limits)
    assert found == bigquery.Result(
        job="job",
        bytes=512,
        columns=("id",),
        rows=((1,), (2,)),
        billed=1024,
    )
    args, options = query.calls[-1]
    assert args == ("SELECT 1",)
    assert options["job_config"] == {"maximum_bytes_billed": 1234}
    assert options["api_method"] == "QUERY"
    assert result.calls[-1][1] == {"max_results": 5}
    adapter.run("SELECT 2")
    assert query.calls[-1][1]["job_config"] == {}
    assert result.calls[-1][1] == {"max_results": None}


def test_plan() -> None:
    """Cloud dry-runs through jobs.query under the byte cap."""
    adapter, query, _ = cloud()
    limits = values.Limits(bytes=4321)
    assert adapter.plan("SELECT 1", limits) == bigquery.Result(
        job="job", bytes=512
    )
    assert query.calls[-1][1] == {
        "job_config": {
            "dry_run": True,
            "use_query_cache": False,
            "maximum_bytes_billed": 4321,
        },
        "api_method": "QUERY",
    }
    assert adapter.permits("acme.sales.orders", "bigquery.tables.getData")
    assert not adapter.permits("acme.sales.orders", "bigquery.tables.update")
    assert adapter.locate("acme.sales") == "EU"


def test_reach() -> None:
    """The default connect wraps a real client without a login."""
    adapter = bigquery.reach(fakes.create(auth.AnonymousCredentials), "acme")
    assert isinstance(adapter, bigquery.Cloud)
    assert adapter.client.project == "acme"
    assert adapter.config.__name__ == "QueryJobConfig"


def test_history() -> None:
    """History reads successful SELECT jobs per region, newest first."""
    day = datetime.timedelta(days=1)
    fake = Fake(
        {
            "region-us.INFORMATION_SCHEMA.JOBS": answer(
                "query creation_time",
                ("SELECT 1", WRITTEN),
                ("SELECT 2", WRITTEN - 3 * day),
            ),
            "region-eu.INFORMATION_SCHEMA.JOBS": answer(
                "query creation_time", ("SELECT 3", WRITTEN - day)
            ),
        }
    )
    fake.regions = {"acme.ledger": "EU"}

    def refuse(credentials: object, project: str) -> bigquery.Client:
        """Fails, since history must never use a caller's client.

        Args:
            credentials: The caller's credentials.
            project: The project.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError(f"connected for {project} as {credentials}")

    subject = bigquery.Bigquery(
        "warehouse", fake, "acme", ["sales", "ledger"], refuse, cap=2
    )
    assert subject.history(7) == ("SELECT 1", "SELECT 3")
    statements = [run for run, limits in fake.runs if limits is None]
    assert [run.split("`")[1] for run in statements] == [
        "acme.region-eu.INFORMATION_SCHEMA.JOBS",
        "acme.region-us.INFORMATION_SCHEMA.JOBS",
    ]
    for clause in (
        "INTERVAL 7 DAY",
        "job_type = 'QUERY'",
        "state = 'DONE'",
        "error_result IS NULL",
        "statement_type = 'SELECT'",
        "ORDER BY creation_time DESC LIMIT 2",
    ):
        assert clause in statements[0]


def test_days() -> None:
    """History needs positive whole days; the cap defaults to 5000."""
    subject = source(Fake())
    assert subject.cap == 5000
    assert not subject.history(1)
    for days in (0, -1, True, 1.5):
        with pytest.raises(errors.Invalid):
            subject.history(days)  # type: ignore[arg-type]


def test_check() -> None:
    """Check dry-runs with placeholders as NULL and never executes."""
    fake = Fake()
    subject = source(fake)
    statement = "SELECT id FROM acme.sales.orders WHERE amount > ? AND id = ?"
    assert subject.check(statement)
    assert fake.plans == [
        (
            "SELECT id FROM acme.sales.orders"
            " WHERE amount > NULL AND id = NULL",
            values.Limits(),
        )
    ]
    assert not fake.runs


def test_unresolved() -> None:
    """Invalid or unknown names give False; other errors propagate."""
    for failure in (
        fakes.create(exceptions.BadRequest, "Unrecognized name: amont"),
        fakes.create(exceptions.NotFound, "Not found: Table acme:x.y"),
    ):
        assert not source(Fake(failure=failure)).check("SELECT ?")
    cases: list[tuple[Exception, type[errors.Error]]] = [
        (fakes.create(exceptions.Forbidden, "Access Denied"), errors.Denial),
        (fakes.create(exceptions.Unauthorized, "expired"), errors.Denial),
        (
            fakes.create(exceptions.Forbidden, "insufficient scopes"),
            errors.Breach,
        ),
        (
            fakes.create(exceptions.BadRequest, "not allowed: readonly"),
            errors.Breach,
        ),
    ]
    for failure, expected in cases:
        with pytest.raises(expected):
            source(Fake(failure=failure)).check("SELECT 1")
