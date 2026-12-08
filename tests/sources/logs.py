# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the Cloud Logging source, on a fake Client."""

import datetime
import json
import types
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from google.api_core import exceptions
from google.auth import credentials as auth

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import logs
from tests.conformance import sources
from tests.sources import fakes

CREDENTIALS = object()
AUDIT = "cloudaudit.googleapis.com/activity"
START = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
ENTRY = {
    "timestamp": "2026-12-01T10:00:00Z",
    "logName": "projects/acme/logs/app",
    "severity": "ERROR",
    "jsonPayload": {
        "status": 500,
        "ok": False,
        "ratio": 0.5,
        "tags": ["a"],
        "meta": {},
        "user": {"id": "u1"},
    },
    "trace": None,
}


class Fake:
    """A Cloud Logging Client that answers from canned entries.

    Attributes:
        logs: The log IDs the project holds.
        found: The entries every filter matches.
        failure: An exception every call raises, if any.
        calls: Every filter and count asked for.
    """

    def __init__(
        self,
        found: Sequence[Mapping[str, Any]] = (ENTRY,),
        failure: Exception | None = None,
    ) -> None:
        """Prepares the fake.

        Args:
            found: The entries every filter matches.
            failure: An exception every call raises, if any.
        """
        self.logs = ["other", AUDIT, "app"]
        self.found = list(found)
        self.failure = failure
        self.calls: list[tuple[str, int]] = []

    def names(self) -> list[str]:
        """Lists the project's log IDs.

        Returns:
            The log IDs, unordered.
        """
        return self.logs

    def entries(self, text: str, count: int) -> list[Mapping[str, Any]]:
        """Records the filter and returns the canned entries.

        Args:
            text: The filter.
            count: The maximum number of entries.

        Returns:
            Every canned entry, ignoring count, so caps are tested.

        Raises:
            Exception: The configured failure.
        """
        if self.failure:
            raise self.failure
        self.calls.append((text, count))
        return self.found


def source(
    fake: Fake, caller: Fake | None = None, bound: Sequence[str] = ()
) -> logs.Logs:
    """Builds a source on fakes.

    Args:
        fake: The client for surveys and profiles.
        caller: The caller's client; the survey client when None.
        bound: The bound log IDs.

    Returns:
        The source.
    """

    def connect(credentials: object, project: str) -> logs.Client:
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

    return logs.Logs("audit", fake, "acme", bound, connect)


def statement(text: str = 'severity="ERROR"', hours: int = 1) -> str:
    """Writes a JSON query statement.

    Args:
        text: The filter.
        hours: The window's length in hours.

    Returns:
        The statement.
    """
    end = START + datetime.timedelta(hours=hours)
    return json.dumps(
        {"filter": text, "start": START.isoformat(), "end": end.isoformat()}
    )


def test_conformance() -> None:
    """The Logs source honours the Source contract."""
    writes = ["DELETE logs", "{}", '{"filter": "x"}', "[1]"]
    sources.verify(source(Fake(), bound=["app"]), CREDENTIALS, writes)


def test_survey() -> None:
    """Survey keeps bound logs and samples their field paths."""
    fake = Fake()
    assets = source(fake, bound=["app", AUDIT, "gone"]).survey()
    assert [asset.name for asset in assets] == ["app", AUDIT]
    assert {asset.kind for asset in assets} == {"log"}
    kinds = {column.name: column.kind for column in assets[0].columns}
    assert kinds == {
        "jsonPayload.meta": "RECORD",
        "jsonPayload.ok": "BOOLEAN",
        "jsonPayload.ratio": "FLOAT",
        "jsonPayload.status": "INTEGER",
        "jsonPayload.tags": "ARRAY",
        "jsonPayload.user.id": "STRING",
        "logName": "STRING",
        "severity": "STRING",
        "timestamp": "STRING",
        "trace": "NULL",
    }
    texts = [text for text, _ in fake.calls]
    assert 'logName="projects/acme/logs/app"' in texts[0]
    assert "cloudaudit.googleapis.com%2Factivity" in texts[1]
    every = source(Fake()).survey()
    assert [asset.name for asset in every] == ["app", AUDIT, "other"]


def test_fingerprint() -> None:
    """A new field changes the structure hash."""
    subject = source(Fake())
    first = subject.fingerprint(subject.survey()[0])
    grown = source(Fake([ENTRY | {"labels": {"zone": "a"}}]))
    second = grown.fingerprint(grown.survey()[0])
    assert first.structure != second.structure
    assert first.identity == second.identity


def test_balanced() -> None:
    """Only balanced filters may be wrapped in parentheses."""
    assert logs.balanced('a="(" AND (b OR c)')
    assert logs.balanced(r'a="\"" AND b')
    assert not logs.balanced("a) OR (b")
    assert not logs.balanced('a="open')
    assert not logs.balanced("(a")
    assert not logs.balanced("a\\")


def test_window() -> None:
    """A window longer than limits.window is a breach."""
    subject = source(Fake())
    limits = values.Limits(window=datetime.timedelta(hours=2))
    subject.query(statement(hours=2), CREDENTIALS, limits)
    with pytest.raises(errors.Breach):
        subject.query(statement(hours=3), CREDENTIALS, limits)


def test_malformed() -> None:
    """Anything but a filter over a zoned, forward window is refused."""
    subject = source(Fake())
    bad = [
        "logName=app",
        "[]",
        json.dumps({"filter": "a", "start": "x", "end": "y"}),
        json.dumps({"filter": "a", "start": 1, "end": 2}),
        json.dumps(
            {"filter": "a", "start": "2026-12-01", "end": "2026-12-02"}
        ),
        json.dumps({"filter": "a", "start": "now", "end": "later", "x": 1}),
        statement(hours=0),
        statement(text="a) OR (b"),
    ]
    for text in bad:
        with pytest.raises(errors.Breach):
            subject.query(text, CREDENTIALS, values.Limits())


def test_query() -> None:
    """A query is confined to its window and logs, and capped."""
    caller = Fake([ENTRY] * 5)
    subject = source(Fake(), caller, bound=["app"])
    receipt = subject.query(statement(), CREDENTIALS, values.Limits(entries=3))
    text, count = caller.calls[-1]
    assert count == 3
    assert text == (
        '(severity="ERROR")'
        ' AND timestamp>="2026-12-01T00:00:00+00:00"'
        ' AND timestamp<"2026-12-01T01:00:00+00:00"'
        ' AND (logName="projects/acme/logs/app")'
    )
    assert receipt.statement == text
    assert receipt.columns == logs.COLUMNS
    assert len(receipt.rows) == 3
    timestamp, log, severity, payload = receipt.rows[0]
    assert (timestamp, log, severity) == (
        "2026-12-01T10:00:00Z",
        "app",
        "ERROR",
    )
    assert json.loads(str(payload))["status"] == 500


def test_rows() -> None:
    """Text payloads pass through and an empty filter is dropped."""
    caller = Fake([{"textPayload": "boot"}])
    subject = source(Fake(), caller)
    receipt = subject.query(statement(text=" "), CREDENTIALS, values.Limits())
    assert receipt.rows == (("", "", "DEFAULT", "boot"),)
    assert caller.calls[-1][0].startswith("timestamp>=")


def test_denial() -> None:
    """A permission error from Cloud Logging is a denial."""
    for failure in (
        fakes.create(exceptions.Forbidden, "no"),
        fakes.create(exceptions.Unauthorized, "no"),
    ):
        subject = source(Fake(), Fake(failure=failure))
        with pytest.raises(errors.Denial):
            subject.query(statement(), CREDENTIALS, values.Limits())


def test_authorize() -> None:
    """Authorize lists one entry with the caller's credentials."""
    caller = Fake()
    subject = source(Fake(), caller)
    asset = subject.survey()[0]
    assert subject.authorize(asset, CREDENTIALS)
    assert caller.calls == [('(logName="projects/acme/logs/app")', 1)]
    denied = source(
        Fake(), Fake(failure=fakes.create(exceptions.Forbidden, "no"))
    )
    assert not denied.authorize(asset, CREDENTIALS)


def test_profile() -> None:
    """Freshness breaks when the newest entry is too old."""
    now = datetime.datetime.now(datetime.timezone.utc)
    recent = {"timestamp": (now - datetime.timedelta(minutes=1)).isoformat()}
    claim = values.Claim(kind="freshness", column="timestamp")
    asset = values.Asset(source="audit", name="app", kind="log")
    held = source(Fake([recent])).profile(asset, [claim])
    assert held.rows is None
    assert not held.broken
    assert held.modified is not None
    stale = {"timestamp": "2020-01-01T00:00:00Z"}
    old = source(Fake([stale])).profile(asset, [claim])
    assert old.broken == (claim,)
    empty = source(Fake([])).profile(asset, [claim])
    assert empty.modified is None and empty.broken == (claim,)
    unread = source(Fake([{"timestamp": "soon"}])).profile(asset, [claim])
    assert unread.modified is None
    with pytest.raises(errors.Invalid):
        source(Fake()).profile(asset, [values.Claim("unique", "x")])


def test_cloud() -> None:
    """Cloud decodes log names and lists entries newest first."""
    names = fakes.Recorder(
        ["projects/acme/logs/app", "projects/acme/logs/a%2Fb"]
    )
    entry = types.SimpleNamespace(to_api_repr=fakes.Recorder(ENTRY).call)
    listed = fakes.Recorder([entry])
    adapter = logs.Cloud(
        types.SimpleNamespace(list_entries=listed.call),
        types.SimpleNamespace(list_logs=names.call),
        "acme",
    )
    assert adapter.names() == ["app", "a/b"]
    assert names.calls[0][1] == {"parent": "projects/acme"}
    assert adapter.entries("severity>=ERROR", 7) == [ENTRY]
    assert listed.calls[0][1] == {
        "resource_names": ["projects/acme"],
        "filter_": "severity>=ERROR",
        "order_by": "timestamp desc",
        "max_results": 7,
    }


def test_reach() -> None:
    """The default connect wraps real clients without a login."""
    adapter = logs.reach(fakes.create(auth.AnonymousCredentials), "acme")
    assert isinstance(adapter, logs.Cloud)
    assert adapter.project == "acme"
    assert adapter.client.project == "acme"
