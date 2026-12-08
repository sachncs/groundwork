# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Logs: Cloud Logging logs, surveyed by name and sampled fields.

The Logs source binds some logs of one project. A survey lists the
project's log names and samples recent entries of each bound log for
its field paths. A query is a JSON statement naming a filter and a
time window; the window may not exceed limits.window, the filter is
confined to the bound logs, and at most limits.entries come back.

Platform access goes through a Client. The default, reach, wraps the
google-cloud-logging clients in Cloud; tests pass a fake Client.

Typical use:

    >>> from groundwork.sources import logs
    >>> logs.balanced('severity="ERROR" AND (a OR b)')
    True
    >>> logs.balanced('severity="ERROR")')
    False
"""

import dataclasses
import datetime
import importlib
import json
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, Protocol

from google.api_core import exceptions

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import fingerprints
from groundwork.sources import freshness

SAMPLE = 20
KEYS = frozenset({"filter", "start", "end"})
COLUMNS = ("timestamp", "log", "severity", "payload")
PAYLOADS = ("jsonPayload", "textPayload", "protoPayload")

# The Client protocol states its contract in docstrings, so its stubs
# document returns that their bodies cannot show.
# pylint: disable=redundant-returns-doc


class Client(Protocol):
    """The Cloud Logging calls a Logs source makes.

    Cloud adapts the google-cloud-logging clients to this protocol, so
    a fake can stand in for it in tests.
    """

    def names(self) -> Sequence[str]:
        """Lists the IDs of the project's logs.

        Returns:
            Log IDs, such as "cloudaudit.googleapis.com/activity".
        """
        ...

    def entries(self, text: str, count: int) -> Sequence[Mapping[str, Any]]:
        """Lists log entries that match a filter, newest first.

        Args:
            text: The Logging query language filter.
            count: The maximum number of entries.

        Returns:
            The entries in their JSON (API) form.
        """
        ...


class Cloud:
    """Adapts the google-cloud-logging clients to the Client protocol.

    Attributes:
        client: A google.cloud.logging.Client.
        service: A LoggingServiceV2Client, which can list log names.
        project: The project whose logs are read.
    """

    def __init__(self, client: Any, service: Any, project: str) -> None:
        """Wraps the clients.

        Args:
            client: A google.cloud.logging.Client.
            service: A LoggingServiceV2Client.
            project: The project whose logs are read.
        """
        self.client = client
        self.service = service
        self.project = project

    def names(self) -> list[str]:
        """Lists the IDs of the project's logs.

        Returns:
            Log IDs, decoded from their resource names.
        """
        parent = f"projects/{self.project}"
        return [
            urllib.parse.unquote(name.removeprefix(f"{parent}/logs/"))
            for name in self.service.list_logs(parent=parent)
        ]

    def entries(self, text: str, count: int) -> list[Mapping[str, Any]]:
        """Lists log entries that match a filter, newest first.

        Args:
            text: The Logging query language filter.
            count: The maximum number of entries.

        Returns:
            The entries in their JSON (API) form.
        """
        found = self.client.list_entries(
            resource_names=[f"projects/{self.project}"],
            filter_=text,
            order_by="timestamp desc",
            max_results=count,
        )
        return [entry.to_api_repr() for entry in found]


def reach(credentials: Any, project: str) -> Client:
    """Builds a Client from a caller's Google credentials.

    Args:
        credentials: google.auth credentials for the caller.
        project: The project whose logs are read.

    Returns:
        A Cloud wrapping the google-cloud-logging clients.
    """
    # The library loads here, so that importing this module and testing
    # it with a fake client never touch the cloud library or a login.
    logging = importlib.import_module("google.cloud.logging")
    service = importlib.import_module(
        "google.cloud.logging_v2.services.logging_service_v2"
    )
    return Cloud(
        logging.Client(project=project, credentials=credentials),
        service.LoggingServiceV2Client(credentials=credentials),
        project,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class Window:
    """A parsed query: a filter over a closed-open time window.

    Attributes:
        text: The caller's Logging filter, possibly empty.
        start: The first instant, timezone-aware.
        end: The instant after the last, timezone-aware.
    """

    text: str
    start: datetime.datetime
    end: datetime.datetime


def parse(statement: str) -> Window:
    """Reads a JSON query statement.

    Args:
        statement: JSON with exactly "filter", "start" and "end",
            where start and end are ISO 8601 times with a zone.

    Returns:
        The window.

    Raises:
        errors.Breach: The statement is not such JSON, the window is
            empty or reversed, or the filter is unbalanced.
    """
    try:
        found = json.loads(statement)
        if not isinstance(found, dict) or set(found) != KEYS:
            raise ValueError("expected filter, start and end")
        window = Window(
            text=str(found["filter"]),
            start=datetime.datetime.fromisoformat(found["start"]),
            end=datetime.datetime.fromisoformat(found["end"]),
        )
        if window.start.tzinfo is None or window.end.tzinfo is None:
            raise ValueError("times need a zone")
    except (TypeError, ValueError) as error:
        raise errors.Breach(f"not a log query: {error}") from error
    if window.end <= window.start:
        raise errors.Breach("the window ends before it starts")
    if not balanced(window.text):
        raise errors.Breach("the filter has unbalanced quotes or brackets")
    return window


def balanced(text: str) -> bool:
    """Reports whether a filter's quotes and parentheses are balanced.

    A balanced filter cannot escape the parentheses it is wrapped in,
    so the window and log bounds that follow it always apply.

    Args:
        text: A Logging filter.

    Returns:
        True when every quote closes and parentheses never go below
        zero and end at zero.
    """
    depth, quoted, escaped = 0, False, False
    for mark in text:
        if escaped:
            escaped = False
        elif mark == "\\":
            escaped = True
        elif mark == '"':
            quoted = not quoted
        elif not quoted and mark in "()":
            depth += 1 if mark == "(" else -1
            if depth < 0:
                return False
    return depth == 0 and not quoted and not escaped


def flatten(
    node: Mapping[str, Any], trail: str = ""
) -> Iterator[values.Column]:
    """Lists the leaf field paths of a log entry.

    Args:
        node: An entry, or a nested part of one.
        trail: The path of node within the entry.

    Yields:
        One column per leaf, named by its dotted path.
    """
    for key, value in sorted(node.items()):
        path = f"{trail}.{key}" if trail else str(key)
        if isinstance(value, Mapping) and value:
            yield from flatten(value, path)
        else:
            yield values.Column(name=path, kind=kind(value))


def kind(value: object) -> str:
    """Names the JSON type of a field value.

    Args:
        value: A leaf value of a log entry.

    Returns:
        "BOOLEAN", "INTEGER", "FLOAT", "ARRAY", "RECORD", "NULL" or
        "STRING".
    """
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, int):
        return "INTEGER"
    if isinstance(value, float):
        return "FLOAT"
    if isinstance(value, list):
        return "ARRAY"
    if isinstance(value, Mapping):
        return "RECORD"
    return "NULL" if value is None else "STRING"


def moment(entry: Mapping[str, Any]) -> datetime.datetime | None:
    """Reads when an entry happened.

    Args:
        entry: A log entry in JSON form.

    Returns:
        The entry's timestamp, or None when absent or unreadable.
    """
    try:
        return datetime.datetime.fromisoformat(str(entry["timestamp"]))
    except (KeyError, ValueError):
        return None


class Logs:
    """A Cloud Logging source bound to some logs of one project.

    Attributes:
        name: The configured source name.
        client: The Client used for surveys and profiles.
        project: The project whose logs are read.
        logs: The bound log IDs; empty binds every log.
        connect: Builds a Client from a caller's credentials.
    """

    def __init__(
        self,
        name: str,
        client: Client,
        project: str,
        logs: Sequence[str],
        connect: Callable[[Any, str], Client] = reach,
    ) -> None:
        """Binds the source to its logs.

        Args:
            name: The configured source name.
            client: The Client used for surveys and profiles.
            project: The project whose logs are read.
            logs: The log IDs to bind; empty binds every log.
            connect: Builds a Client from a caller's credentials.
        """
        self.name = name
        self.client = client
        self.project = project
        self.logs = tuple(sorted(logs))
        self.connect = connect

    def resource(self, log: str) -> str:
        """Names a log as Cloud Logging does in filters.

        Args:
            log: A log ID.

        Returns:
            The full log name, with the ID URL-encoded.
        """
        encoded = urllib.parse.quote(log, safe="")
        return f"projects/{self.project}/logs/{encoded}"

    def scope(self, logs: Sequence[str]) -> str:
        """Writes a filter clause that admits only some logs.

        Args:
            logs: The log IDs to admit.

        Returns:
            The clause, or an empty string when logs is empty.
        """
        names = " OR ".join(f'logName="{self.resource(log)}"' for log in logs)
        return f"({names})" if names else ""

    def survey(self) -> list[values.Asset]:
        """Lists the bound logs and samples each one's field paths.

        Returns:
            One asset per bound log that exists, ordered by log ID.
        """
        names = sorted(set(self.client.names()))
        assets = []
        for log in names:
            if self.logs and log not in self.logs:
                continue
            fields: dict[str, values.Column] = {}
            for entry in self.client.entries(self.scope([log]), SAMPLE):
                for column in flatten(entry):
                    fields.setdefault(column.name, column)
            assets.append(
                values.Asset(
                    source=self.name,
                    name=log,
                    kind="log",
                    columns=tuple(fields[path] for path in sorted(fields)),
                )
            )
        return assets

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
        """Reads when the log last received an entry.

        Args:
            asset: The log to profile.
            claims: The claims to re-check; only freshness applies.

        Returns:
            No row count, the newest entry's time and broken claims.

        Raises:
            errors.Invalid: A claim is not about freshness.
        """
        found = self.client.entries(self.scope([asset.name]), 1)
        newest = moment(found[0]) if found else None
        now = datetime.datetime.now(datetime.timezone.utc)
        broken = []
        for claim in claims:
            if claim.kind != "freshness":
                raise errors.Invalid(f"a log cannot hold {claim.kind!r}")
            if freshness.stale(claim, newest, now):
                broken.append(claim)
        return values.Profile(rows=None, modified=newest, broken=tuple(broken))

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Asks Cloud Logging whether the caller may read a log.

        Args:
            asset: The log in question.
            credentials: The caller's Google credentials.

        Returns:
            True when the caller can list the log's entries.
        """
        try:
            client = self.connect(credentials, self.project)
            client.entries(self.scope([asset.name]), 1)
        except (exceptions.Forbidden, exceptions.Unauthorized):
            return False
        return True

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Reads the entries a filter matches within a time window.

        Args:
            statement: JSON with "filter", "start" and "end".
            credentials: The caller's Google credentials.
            limits: The caps the call must obey.

        Returns:
            The receipt: the composed filter and at most
            limits.entries entries, newest first.

        Raises:
            errors.Breach: The statement is not a log query or its
                window is longer than limits.window.
            errors.Denial: Cloud Logging denied the caller.
        """
        window = parse(statement)
        if window.end - window.start > limits.window:
            raise errors.Breach("the window is longer than allowed")
        clauses = [
            f"({window.text})" if window.text.strip() else "",
            f'timestamp>="{window.start.isoformat()}"',
            f'timestamp<"{window.end.isoformat()}"',
            self.scope(self.logs),
        ]
        text = " AND ".join(clause for clause in clauses if clause)
        try:
            client = self.connect(credentials, self.project)
            found = client.entries(text, limits.entries)
        except (exceptions.Forbidden, exceptions.Unauthorized) as error:
            raise errors.Denial(str(error)) from error
        rows = tuple(self.row(entry) for entry in found[: limits.entries])
        return values.Receipt(
            source=self.name, statement=text, columns=COLUMNS, rows=rows
        )

    def row(self, entry: Mapping[str, Any]) -> tuple[str, ...]:
        """Renders one entry as a result row.

        Args:
            entry: A log entry in JSON form.

        Returns:
            The timestamp, log ID, severity and payload as text.
        """
        prefix = f"projects/{self.project}/logs/"
        log = urllib.parse.unquote(
            str(entry.get("logName", "")).removeprefix(prefix)
        )
        payload = next((entry[key] for key in PAYLOADS if key in entry), "")
        if not isinstance(payload, str):
            payload = json.dumps(payload, sort_keys=True, default=str)
        return (
            str(entry.get("timestamp", "")),
            log,
            str(entry.get("severity", "DEFAULT")),
            payload,
        )
