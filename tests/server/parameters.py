# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: parameters are declared, converted and bound, never inlined."""

import datetime
import decimal
import types
from collections.abc import Callable
from typing import Any

import pytest
from google.api_core import exceptions

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import parameters
from groundwork.sources import bigquery
from tests.server import fakes

LIMITS = values.Limits(rows=2, bytes=100)
UTC = datetime.timezone.utc


def test_declare() -> None:
    """Declarations default to required strings unless told so."""
    declared = parameters.declare(
        [
            {"name": "basis"},
            {"name": "end", "type": "DATE", "required": False},
            {"name": "scale", "type": "integer", "default": 1},
            {"name": "entities", "type": "array<string>"},
            {"name": "sizes", "type": "ARRAY< int64 >", "required": False},
            {"name": "ends", "type": "array<date>"},
        ]
    )
    assert declared == (
        parameters.Declaration("basis", "STRING", True, None),
        parameters.Declaration("end", "DATE", False, None),
        parameters.Declaration("scale", "INT64", False, 1),
        parameters.Declaration("entities", "STRING", True, None, True),
        parameters.Declaration("sizes", "INT64", False, None, True),
        parameters.Declaration("ends", "DATE", True, None, True),
    )
    assert parameters.declare(None) == parameters.declare("") == ()
    for listed, message in (
        ("basis", "must be a list"),
        (["basis"], "must be a mapping"),
        ([{"name": "bad name"}], "bad or repeated"),
        ([{"name": "a"}, {"name": "a"}], "bad or repeated"),
        ([{"name": "a", "type": "blob"}], "unknown type"),
        ([{"name": "a", "type": "array<blob>"}], "unknown type"),
        ([{"name": "a", "type": "array<array<string>>"}], "unknown type"),
        ([{"name": "a", "type": "array"}], "unknown type"),
    ):
        with pytest.raises(errors.Invalid, match=message):
            parameters.declare(listed)


def test_convert() -> None:
    """Each type reads JSON values and refuses what does not fit."""
    moment = datetime.datetime(2026, 3, 31, tzinfo=UTC)
    good: tuple[tuple[str, object, object], ...] = (
        ("STRING", "x", "x"),
        ("BOOL", True, True),
        ("BOOL", "FALSE", False),
        ("INT64", "42", 42),
        ("INT64", 42.0, 42),
        ("FLOAT64", "1.5", 1.5),
        ("NUMERIC", 0.1, decimal.Decimal("0.1")),
        ("DATE", "2026-03-31", datetime.date(2026, 3, 31)),
        ("DATE", datetime.date(2026, 3, 31), datetime.date(2026, 3, 31)),
        ("TIMESTAMP", "2026-03-31T00:00:00+00:00", moment),
        ("TIMESTAMP", moment, moment),
    )
    for kind, value, expected in good:
        assert parameters.convert(kind, value) == expected, (kind, value)
    bad: tuple[tuple[str, object], ...] = (
        ("STRING", 1),
        ("BOOL", "maybe"),
        ("INT64", True),
        ("INT64", 1.5),
        ("INT64", [1]),
        ("FLOAT64", "nan"),
        ("NUMERIC", "x"),
        ("DATE", 20260331),
        ("DATE", "31/03/2026"),
        ("TIMESTAMP", "2026-03-31T00:00:00"),
        ("TIMESTAMP", 5),
    )
    for kind, value in bad:
        with pytest.raises(errors.Invalid, match="is not a valid"):
            parameters.convert(kind, value)


def test_bind() -> None:
    """Values bind by name; arrays take lists; defaults fill gaps."""
    declared = parameters.declare(
        [
            {"name": "entities", "type": "array<string>"},
            {"name": "end", "type": "date", "required": False},
            {"name": "scale", "type": "int64", "default": "1"},
            {"name": "sizes", "type": "array<int64>", "required": False},
        ]
    )
    bound = parameters.bind(declared, {"entities": ["a", "b"]})
    assert bound == (
        parameters.Parameter("entities", "STRING", ("a", "b"), True),
        parameters.Parameter("end", "DATE", None),
        parameters.Parameter("scale", "INT64", 1),
        parameters.Parameter("sizes", "INT64", (), True),
    )
    with pytest.raises(errors.Invalid, match="missing parameters: entities"):
        parameters.bind(declared, {"entities": None})
    with pytest.raises(errors.Invalid, match="unknown parameters: x"):
        parameters.bind(declared, {"entities": ["a"], "x": 1})
    statement = "SELECT @Scale, @entitiesx FROM t"
    assert [found.name for found in parameters.used(bound, statement)] == [
        "scale"
    ]


def test_arrays() -> None:
    """Arrays take lists of their kind; scalars refuse lists."""
    declared = parameters.declare(
        [
            {"name": "entities", "type": "array<string>"},
            {"name": "ends", "type": "array<date>"},
            {"name": "basis", "type": "string"},
        ]
    )
    bound = parameters.bind(
        declared,
        {"entities": ("a",), "ends": ["2026-03-31"], "basis": "standalone"},
    )
    assert bound[1] == parameters.Parameter(
        "ends", "DATE", (datetime.date(2026, 3, 31),), True
    )
    cases: tuple[tuple[dict[str, object], str], ...] = (
        ({"entities": "a", "ends": [], "basis": "x"}, "takes a list"),
        ({"entities": ["a"], "ends": [], "basis": ["x"]}, "not a list"),
        ({"entities": [None], "ends": [], "basis": "x"}, "is not a valid"),
        ({"entities": ["a"], "ends": ["31/03"], "basis": "x"}, "not a valid"),
        ({"entities": [1], "ends": [], "basis": "x"}, "is not a valid"),
    )
    for given, message in cases:
        with pytest.raises(errors.Invalid, match=message):
            parameters.bind(declared, given)


class Rows:
    """The row iterator a finished job returns.

    Attributes:
        schema: The result's fields, each with a name.
        rows: The rows, each with values().
    """

    def __init__(self, count: int) -> None:
        """Keeps the first rows, as max_results asks.

        Args:
            count: The row cap.
        """
        self.schema = [
            types.SimpleNamespace(name="n"),
            types.SimpleNamespace(name="s"),
        ]
        found = ((1, "a"), (2, "b"), (3, "c"))[:count]
        self.rows = [
            types.SimpleNamespace(values=row.__iter__) for row in found
        ]

    def __iter__(self) -> Any:
        """Iterates the rows.

        Returns:
            An iterator over the rows.
        """
        return iter(self.rows)


class Library:
    """A stand-in for the google.cloud.bigquery module.

    module() exposes its one-word methods under the library's names.

    Attributes:
        sent: Each statement with its job configuration and options.
        made: Each client's options.
    """

    def __init__(self) -> None:
        """Creates the stand-in."""
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.made: list[dict[str, Any]] = []

    def client(self, **options: Any) -> Any:
        """Builds a client, as the library's Client class does.

        Args:
            **options: The project and credentials.

        Returns:
            A client whose query records its call.
        """
        self.made.append(options)
        return types.SimpleNamespace(query=self.query)

    def query(self, statement: str, **options: Any) -> Any:
        """Records a job and returns it finished.

        Args:
            statement: The SQL.
            **options: The job configuration and API method.

        Returns:
            The job, with the library's attribute names.
        """
        config = options["job_config"]
        self.sent.append((statement, {**config, **options}))
        return types.SimpleNamespace(
            job_id="job-1",
            total_bytes_processed=None if config["dry_run"] else "64",
            total_bytes_billed=None if config["dry_run"] else "128",
            result=lambda **found: Rows(found["max_results"]),
        )

    def configure(self, **options: Any) -> dict[str, Any]:
        """Builds a job configuration.

        Args:
            **options: The configuration.

        Returns:
            The options.
        """
        return options

    def scalar(self, *fields: Any) -> tuple[Any, ...]:
        """Builds a scalar parameter.

        Args:
            *fields: Name, type and value.

        Returns:
            The fields, tagged.
        """
        return ("scalar", *fields)

    def array(self, *fields: Any) -> tuple[Any, ...]:
        """Builds an array parameter.

        Args:
            *fields: Name, type and values.

        Returns:
            The fields, tagged.
        """
        return ("array", *fields)

    def module(self) -> Any:
        """Presents the stand-in under the library's names.

        Returns:
            A namespace shaped like google.cloud.bigquery.
        """
        return types.SimpleNamespace(
            Client=self.client,
            QueryJobConfig=self.configure,
            ScalarQueryParameter=self.scalar,
            ArrayQueryParameter=self.array,
        )


def test_cloud() -> None:
    """Cloud sends values as query parameters through jobs.query."""
    library = Library()
    cloud = parameters.Cloud("acme", library.module())
    bound = (
        parameters.Parameter("basis", "STRING", "standalone"),
        parameters.Parameter("entities", "STRING", ("a", "b"), True),
        parameters.Parameter("none", "INT64", (), True),
        parameters.Parameter("end", "DATE", None),
    )
    plan = cloud.submit("SELECT @basis", bound, "creds", LIMITS, True)
    assert plan == bigquery.Result(job="job-1", bytes=0)
    result = cloud.submit("SELECT @basis", bound, "creds", LIMITS, False)
    assert result.columns == ("n", "s") and result.bytes == 64
    assert result.billed == 128
    assert result.rows == ((1, "a"), (2, "b"))
    statement, options = library.sent[1]
    assert statement == "SELECT @basis"
    assert options["query_parameters"] == [
        ("scalar", "basis", "STRING", "standalone"),
        ("array", "entities", "STRING", ["a", "b"]),
        ("array", "none", "INT64", []),
        ("scalar", "end", "DATE", None),
    ]
    assert options["maximum_bytes_billed"] == 100
    assert options["api_method"] == "QUERY"
    assert options["dry_run"] is False and options["use_query_cache"]
    assert library.made[0] == {"project": "acme", "credentials": "creds"}
    assert parameters.Cloud("acme").library is None


def executor(jobs: fakes.Jobs) -> parameters.Executor:
    """Wraps a fake warehouse with recorded jobs.

    Args:
        jobs: Answers parameterized jobs.

    Returns:
        The executor.
    """
    platform = fakes.Platform([("creds", "acme.sales.orders")])
    source = bigquery.Bigquery(
        "warehouse", fakes.Engine(None, platform), "acme", (), platform.connect
    )
    return parameters.Executor(source, jobs.submit)


def test_executor() -> None:
    """Executor runs within caps and delegates Source calls."""
    jobs = fakes.Jobs(size=50)
    runner = executor(jobs)
    receipt = runner.run("WITH t AS (SELECT 1) SELECT @x", (), "creds", LIMITS)
    assert receipt.source == "warehouse" and receipt.job == "run"
    assert receipt.billed == 50
    assert [call[3] for call in jobs.calls] == [True, False]
    asset = values.Asset(
        source="warehouse", name="acme.sales.orders", kind="table"
    )
    assert runner.authorize(asset, "creds")
    assert not runner.authorize(asset, "other")
    assert runner.survey() == []
    assert runner.fingerprint(asset).identity
    assert runner.query("SELECT 7", "creds", LIMITS).rows == ((7,),)
    assert runner.profile(asset, ()).rows is None
    default = parameters.Executor(runner.source)
    assert default.submit.__self__.project == "acme"  # type: ignore[attr-defined]


def test_breach() -> None:
    """Writes and statements over the byte cap never run."""
    jobs = fakes.Jobs(size=500)
    runner = executor(jobs)
    with pytest.raises(errors.Breach, match="SELECT or WITH"):
        runner.run("DELETE FROM t WHERE @x", (), "creds", LIMITS)
    assert not jobs.calls
    with pytest.raises(errors.Breach, match="exceeds the cap"):
        runner.run("SELECT 1", (), "creds", LIMITS)
    assert [call[3] for call in jobs.calls] == [True]


def fault(kind: Callable[..., Any], message: str) -> Any:
    """Builds a google-api-core error, whose constructor is untyped.

    Args:
        kind: The exception class.
        message: Its message.

    Returns:
        The exception.
    """
    return kind(message)


def raiser(error: Exception) -> Callable[..., bigquery.Result]:
    """Builds a submit that always fails.

    Args:
        error: What it raises.

    Returns:
        The submit.
    """

    def fail(*arguments: Any) -> bigquery.Result:
        """Raises the platform error.

        Args:
            *arguments: The submit arguments; ignored.

        Raises:
            Exception: The given error, always.
        """
        del arguments
        raise error

    return fail


def test_translate() -> None:
    """Platform errors become Groundwork errors."""
    cases = (
        (fault(exceptions.Forbidden, "Access Denied"), errors.Denial),
        (fault(exceptions.Forbidden, "insufficient scope"), errors.Breach),
        (fault(exceptions.NotFound, "table gone"), errors.Drift),
        (fault(exceptions.BadRequest, "syntax error"), errors.Invalid),
    )
    for error, kind in cases:
        runner = executor(fakes.Jobs())
        runner.submit = raiser(error)
        with pytest.raises(kind):
            runner.run("SELECT 1", (), "creds", LIMITS)
