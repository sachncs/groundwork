# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Parameters: metric values bound to SQL, never written into it.

A metric declares its parameters in its frontmatter. bind() checks the
caller's values against those declarations and converts each to its
BigQuery type. A type written array<kind>, such as array<string>,
takes a list and binds as a BigQuery array of that kind. The
statement keeps its @name placeholders, and the values travel beside
it as query parameters, so no value can change what the SQL means.

Executor wraps a Bigquery source and adds run(), which sends a
statement with its parameters through an injected submit callable.
The default, Cloud, builds google-cloud-bigquery ScalarQueryParameter
and ArrayQueryParameter values in a QueryJobConfig and sends the job
through jobs.query with the caller's credentials.

Typical use:

    >>> from groundwork.server import parameters
    >>> declared = parameters.declare(
    ...     [{"name": "basis", "type": "string", "required": True},
    ...      {"name": "end", "type": "date", "required": True}])
    >>> bound = parameters.bind(declared, {"basis": "standalone",
    ...                                    "end": "2026-03-31"})
    >>> [(found.name, found.kind, str(found.value)) for found in bound]
    [('basis', 'STRING', 'standalone'), ('end', 'DATE', '2026-03-31')]
    >>> [found.name for found in parameters.used(
    ...     bound, "SELECT 1 WHERE basis = @basis")]
    ['basis']
    >>> listed = parameters.declare(
    ...     [{"name": "entities", "type": "array<string>"}])
    >>> found = parameters.bind(listed, {"entities": ["acme", "globex"]})
    >>> found[0].kind, found[0].value, found[0].array
    ('STRING', ('acme', 'globex'), True)
"""

import dataclasses
import datetime
import decimal
import importlib
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from google.api_core import exceptions

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import bigquery

KINDS = (
    ("string", "STRING"),
    ("date", "DATE"),
    ("timestamp", "TIMESTAMP"),
    ("int", "INT64"),
    ("integer", "INT64"),
    ("int64", "INT64"),
    ("float", "FLOAT64"),
    ("float64", "FLOAT64"),
    ("numeric", "NUMERIC"),
    ("bool", "BOOL"),
    ("boolean", "BOOL"),
)
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
ARRAY = re.compile(r"^array\s*<\s*(?P<kind>[a-z0-9]+)\s*>$")


@dataclasses.dataclass(frozen=True, slots=True)
class Declaration:
    """One parameter a metric declares.

    Attributes:
        name: The name the SQL refers to as @name.
        kind: The BigQuery type, such as "STRING" or "DATE".
        required: True when the caller must give a value.
        default: The value used when an optional one is not given.
        array: True when the parameter takes a list of kind values.
    """

    name: str
    kind: str
    required: bool = True
    default: object = None
    array: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Parameter:
    """One value bound to a statement.

    Attributes:
        name: The name the SQL refers to as @name.
        kind: The BigQuery type of the value or of each element.
        value: The converted value, a tuple for an array, or None.
        array: True when the value is an array of kind values.
    """

    name: str
    kind: str
    value: object
    array: bool = False


Submit = Callable[
    [str, Sequence[Parameter], object, values.Limits, bool], bigquery.Result
]


def resolve(written: object) -> tuple[str, bool] | None:
    """Reads a declared type.

    Args:
        written: The type as the frontmatter writes it, such as
            "date" or "array<string>"; None means "string".

    Returns:
        The BigQuery type of the value or of each element, and
        whether it is an array; None when the type is unknown.
    """
    spelled = str(written or "string").strip().lower()
    listed = ARRAY.match(spelled)
    found = dict(KINDS).get(listed["kind"] if listed else spelled)
    return None if found is None else (found, listed is not None)


def declare(listed: object) -> tuple[Declaration, ...]:
    """Reads a metric's parameters key.

    Args:
        listed: The parsed frontmatter value: a list of mappings with
            name, type, and optionally required and default. A type
            is one of KINDS, or array<kind> for a list of one of them.
            A parameter is required unless it has a default or says
            required: false.

    Returns:
        The declarations, in order.

    Raises:
        groundwork.core.errors.Invalid: An entry is not a mapping, has
            no usable name, repeats a name, or names an unknown type.
    """
    if listed is None or listed == "":
        return ()
    if not isinstance(listed, list):
        raise errors.Invalid("parameters must be a list")
    found: dict[str, Declaration] = {}
    for entry in listed:
        if not isinstance(entry, dict):
            raise errors.Invalid("each parameter must be a mapping")
        name = str(entry.get("name") or "")
        typed = resolve(entry.get("type"))
        if not NAME.match(name) or name in found:
            raise errors.Invalid(f"bad or repeated parameter {name!r}")
        if typed is None:
            raise errors.Invalid(f"parameter {name!r} has an unknown type")
        default = entry.get("default")
        required = entry.get("required", default is None)
        found[name] = Declaration(
            name, typed[0], bool(required), default, typed[1]
        )
    return tuple(found.values())


def text(value: object) -> str:
    """Reads a STRING value.

    Args:
        value: The caller's value.

    Returns:
        The text.

    Raises:
        TypeError: The value is not text.
    """
    if not isinstance(value, str):
        raise TypeError("not text")
    return value


def truth(value: object) -> bool:
    """Reads a BOOL value.

    Args:
        value: A boolean, or "true" or "false" in any case.

    Returns:
        The boolean.

    Raises:
        ValueError: The value is neither.
    """
    if isinstance(value, bool):
        return value
    spelled = str(value).lower()
    if spelled not in ("true", "false"):
        raise ValueError("not a boolean")
    return spelled == "true"


def number(value: object) -> decimal.Decimal:
    """Reads any numeric value exactly, refusing booleans.

    Args:
        value: An int, float, Decimal, or numeric text.

    Returns:
        The exact decimal value.

    Raises:
        TypeError: The value is a boolean or not numeric.
        ArithmeticError: The text is not a finite number.
    """
    if isinstance(value, bool) or not isinstance(
        value, (int, float, str, decimal.Decimal)
    ):
        raise TypeError("not a number")
    exact = decimal.Decimal(str(value).strip())
    if not exact.is_finite():
        raise decimal.InvalidOperation("not finite")
    return exact


def whole(value: object) -> int:
    """Reads an INT64 value.

    Args:
        value: A number with no fractional part.

    Returns:
        The integer.

    Raises:
        ValueError: The value has a fractional part.
    """
    exact = number(value)
    if exact != exact.to_integral_value():
        raise ValueError("not a whole number")
    return int(exact)


def day(value: object) -> datetime.date:
    """Reads a DATE value.

    Args:
        value: A date, or ISO text such as "2026-03-31".

    Returns:
        The date.

    Raises:
        TypeError: The value is neither.
    """
    if isinstance(value, datetime.date) and not isinstance(
        value, datetime.datetime
    ):
        return value
    if not isinstance(value, str):
        raise TypeError("not a date")
    return datetime.date.fromisoformat(value)


def instant(value: object) -> datetime.datetime:
    """Reads a TIMESTAMP value, which must carry its time zone.

    Args:
        value: A datetime, or ISO text with an offset.

    Returns:
        The timezone-aware moment.

    Raises:
        TypeError: The value is neither.
        ValueError: The moment has no time zone.
    """
    if isinstance(value, str):
        value = datetime.datetime.fromisoformat(value)
    if not isinstance(value, datetime.datetime):
        raise TypeError("not a timestamp")
    if value.tzinfo is None:
        raise ValueError("a timestamp needs a time zone")
    return value


def convert(kind: str, value: object) -> object:
    """Converts one caller value to its BigQuery type.

    Args:
        kind: The BigQuery type.
        value: The value as the caller gave it, often as JSON text.

    Returns:
        The value as the BigQuery client expects it.

    Raises:
        groundwork.core.errors.Invalid: The value cannot be read as
            the type.
    """
    readers: dict[str, Callable[[object], object]] = {
        "STRING": text,
        "BOOL": truth,
        "INT64": whole,
        "FLOAT64": lambda value: float(number(value)),
        "NUMERIC": number,
        "DATE": day,
        "TIMESTAMP": instant,
    }
    try:
        return readers[kind](value)
    except (TypeError, ValueError, ArithmeticError) as error:
        raise errors.Invalid(f"{value!r} is not a valid {kind}") from error


def elements(declaration: Declaration, value: object) -> tuple[object, ...]:
    """Converts the list given for an array parameter.

    Args:
        declaration: The array parameter's declaration.
        value: The caller's list, or None for an empty array, since
            BigQuery has no NULL arrays.

    Returns:
        Each element converted to the declared kind, in order.

    Raises:
        groundwork.core.errors.Invalid: The value is not a list, or an
            element is NULL or cannot be read as the kind.
    """
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise errors.Invalid(f"parameter {declaration.name!r} takes a list")
    return tuple(convert(declaration.kind, entry) for entry in value)


def single(declaration: Declaration, value: object) -> object:
    """Converts the value given for a scalar parameter.

    Args:
        declaration: The scalar parameter's declaration.
        value: The caller's value, or None for NULL.

    Returns:
        The converted value, or None.

    Raises:
        groundwork.core.errors.Invalid: The value is a list, or cannot
            be read as the declared type.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        raise errors.Invalid(
            f"parameter {declaration.name!r} takes one value, not a list"
        )
    return convert(declaration.kind, value)


def bind(
    declared: Sequence[Declaration], given: Mapping[str, object]
) -> tuple[Parameter, ...]:
    """Checks and converts a caller's values for a metric.

    An array parameter takes a list; any other parameter takes one
    value.

    Args:
        declared: The metric's declarations.
        given: The caller's values, by name.

    Returns:
        One parameter per declaration, in declared order. An omitted
        optional parameter takes its default, or NULL.

    Raises:
        groundwork.core.errors.Invalid: A required parameter is
            missing, an unknown one is given, a list is given for a
            scalar or a scalar for an array, or a value cannot be
            read as its type.
    """
    names = {declaration.name for declaration in declared}
    unknown = sorted(set(given) - names)
    if unknown:
        raise errors.Invalid("unknown parameters: " + ", ".join(unknown))
    missing = [
        declaration.name
        for declaration in declared
        if declaration.required and given.get(declaration.name) is None
    ]
    if missing:
        raise errors.Invalid("missing parameters: " + ", ".join(missing))
    bound = []
    for declaration in declared:
        value = given.get(declaration.name, declaration.default)
        read = elements if declaration.array else single
        bound.append(
            Parameter(
                declaration.name,
                declaration.kind,
                read(declaration, value),
                declaration.array,
            )
        )
    return tuple(bound)


def used(bound: Sequence[Parameter], statement: str) -> tuple[Parameter, ...]:
    """Keeps the parameters a statement refers to.

    Args:
        bound: The bound parameters.
        statement: The SQL, with @name placeholders.

    Returns:
        The parameters whose @name appears in the statement.
    """
    return tuple(
        parameter
        for parameter in bound
        if re.search(rf"@{re.escape(parameter.name)}\b", statement, re.I)
    )


def argument(library: Any, parameter: Parameter) -> Any:
    """Builds the BigQuery query parameter for one bound value.

    Args:
        library: The google.cloud.bigquery module, or a stand-in.
        parameter: The bound value.

    Returns:
        An ArrayQueryParameter for an array, empty when no list was
        given, or else a ScalarQueryParameter.
    """
    if not parameter.array:
        return library.ScalarQueryParameter(
            parameter.name, parameter.kind, parameter.value
        )
    listed = parameter.value if isinstance(parameter.value, tuple) else ()
    return library.ArrayQueryParameter(
        parameter.name, parameter.kind, list(listed)
    )


class Cloud:
    """Sends parameterized jobs through google-cloud-bigquery.

    Attributes:
        project: The project that runs and pays for jobs.
        library: The google.cloud.bigquery module, or None to import
            it on first use.
    """

    def __init__(self, project: str, library: Any = None) -> None:
        """Creates the adapter.

        Args:
            project: The project that runs and pays for jobs.
            library: The google.cloud.bigquery module, or a stand-in.
        """
        self.project = project
        self.library = library

    def submit(
        self,
        statement: str,
        parameters: Sequence[Parameter],
        credentials: object,
        limits: values.Limits,
        dry: bool,
    ) -> bigquery.Result:
        """Sends one job through jobs.query with bound parameters.

        Args:
            statement: The SQL, with @name placeholders.
            parameters: The values bound to the placeholders.
            credentials: The caller's Google credentials.
            limits: Caps on billed bytes and returned rows.
            dry: True to estimate the bytes without running.

        Returns:
            The job and its bytes, and for a real run the bytes it
            billed, its columns and at most limits.rows rows.
        """
        library = self.library or importlib.import_module(
            "google.cloud.bigquery"
        )
        client = library.Client(project=self.project, credentials=credentials)
        config = library.QueryJobConfig(
            query_parameters=[
                argument(library, parameter) for parameter in parameters
            ],
            maximum_bytes_billed=limits.bytes,
            dry_run=dry,
            use_query_cache=not dry,
        )
        job = client.query(statement, job_config=config, api_method="QUERY")
        processed = int(job.total_bytes_processed or 0)
        if dry:
            return bigquery.Result(job=job.job_id, bytes=processed)
        rows = job.result(max_results=limits.rows)
        return bigquery.Result(
            job=job.job_id,
            bytes=processed,
            columns=tuple(field.name for field in rows.schema),
            rows=tuple(tuple(row.values()) for row in rows),
            billed=int(job.total_bytes_billed or 0),
        )


def translate(error: Exception) -> errors.Error:
    """Turns a BigQuery error into a Groundwork error.

    Args:
        error: A google-api-core exception.

    Returns:
        Breach for a refused write or byte cap, Denial for refused
        access, Drift for a missing table, else Invalid.
    """
    if bigquery.refused(error):
        return errors.Breach(str(error))
    if isinstance(error, (exceptions.Forbidden, exceptions.Unauthorized)):
        return errors.Denial(str(error))
    if isinstance(error, exceptions.NotFound):
        return errors.Drift(str(error))
    return errors.Invalid(str(error))


class Executor:
    """A Bigquery source that also runs parameterized statements.

    It is a Source in its own right: every Source call goes to the
    wrapped Bigquery source unchanged.

    Attributes:
        source: The wrapped Bigquery source.
        name: The source's configured name.
        submit: Sends one parameterized job; see Cloud.submit.
    """

    def __init__(
        self, source: bigquery.Bigquery, submit: Submit | None = None
    ) -> None:
        """Wraps a source.

        Args:
            source: The Bigquery source.
            submit: Sends one parameterized job; defaults to a Cloud
                adapter for the source's project.
        """
        self.source = source
        self.name = source.name
        self.submit = submit or Cloud(source.project).submit

    def survey(self) -> list[values.Asset]:
        """Reads every table and view in the bound datasets.

        Returns:
            The assets, from the wrapped source.
        """
        return self.source.survey()

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Hashes the asset's identity, structure and meaning.

        Args:
            asset: An asset returned by survey.

        Returns:
            The fingerprint, from the wrapped source.
        """
        return self.source.fingerprint(asset)

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Re-checks the data facts the bundle asserts.

        Args:
            asset: The table to profile.
            claims: The claims to re-check.

        Returns:
            The profile, from the wrapped source.
        """
        return self.source.profile(asset, claims)

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Reports whether the caller may read the asset.

        Args:
            asset: The table in question.
            credentials: The caller's Google credentials.

        Returns:
            The wrapped source's answer.
        """
        return self.source.authorize(asset, credentials)

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Runs a caller's statement through the wrapped source.

        Args:
            statement: The SQL.
            credentials: The caller's Google credentials.
            limits: The caps the call must obey.

        Returns:
            The wrapped source's receipt.
        """
        return self.source.query(statement, credentials, limits)

    def run(
        self,
        statement: str,
        parameters: Sequence[Parameter],
        credentials: object,
        limits: values.Limits,
    ) -> values.Receipt:
        """Runs a parameterized read-only statement as the caller.

        The values never enter the statement text. A dry run first
        estimates the bytes, and the job runs only within the cap.

        Args:
            statement: The SQL, with @name placeholders.
            parameters: The values bound to the placeholders.
            credentials: The caller's Google credentials.
            limits: The caps the call must obey.

        Returns:
            The receipt, with the statement exactly as given and the
            bytes the job billed.

        Raises:
            groundwork.core.errors.Breach: The statement does not open
                with SELECT or WITH, would bill more than the byte
                cap, or BigQuery refused it as a write.
            groundwork.core.errors.Denial: BigQuery denied access.
            groundwork.core.errors.Drift: A named table is gone.
            groundwork.core.errors.Invalid: BigQuery rejected it.
        """
        if bigquery.opening(statement) not in bigquery.READS:
            raise errors.Breach("only SELECT or WITH statements may run")
        try:
            plan = self.submit(
                statement, parameters, credentials, limits, True
            )
            if plan.bytes > limits.bytes:
                raise errors.Breach(f"{plan.bytes} bytes exceeds the cap")
            result = self.submit(
                statement, parameters, credentials, limits, False
            )
        except exceptions.GoogleAPICallError as error:
            raise translate(error) from error
        return values.Receipt(
            source=self.name,
            statement=statement,
            job=result.job,
            bytes=result.bytes,
            columns=result.columns,
            rows=result.rows[: limits.rows],
            billed=result.billed,
        )
