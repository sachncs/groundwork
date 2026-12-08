# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: drift lines read through a fake Logs source drive triggers."""

import datetime
import json
import pathlib
import tempfile

from groundwork.bundle import bundle
from groundwork.core import values
from groundwork.watch import drift
from groundwork.watch import watcher
from tests.watch import fakes

HOUR = datetime.timedelta(hours=1)
NOW = fakes.NOW
ORDERS = fakes.table("acme.sales.orders", ("id", "INT64"))
REFUNDS = fakes.table("acme.sales.refunds", ("code", "STRING"))


def monitor(source: fakes.Logbook) -> drift.Monitor:
    """Builds a monitor over the fake log for the groundwork service.

    Args:
        source: The fake Logs source.

    Returns:
        The monitor, reading as "worker".
    """
    return drift.Monitor(source, "groundwork", "worker", values.Limits())


def test_read() -> None:
    """The query filters the service's drift lines within the window."""
    source = fakes.Logbook()
    reader = monitor(source)
    assert not reader.read({}, NOW)
    statement, credentials = source.statements[-1]
    query = json.loads(statement)
    assert 'resource.labels.service_name="groundwork"' in query["filter"]
    assert query["filter"].endswith('jsonPayload.event="drift"')
    assert credentials == "worker"
    assert query["start"] == (NOW - 24 * HOUR).isoformat()
    assert query["end"] == NOW.isoformat()
    recent = {"sources": {"warehouse": {"reconciled": str(NOW - 2 * HOUR)}}}
    reader.read(recent, NOW)
    start = json.loads(source.statements[-1][0])["start"]
    assert datetime.datetime.fromisoformat(start) == NOW - 2 * HOUR
    old = {"sources": {"warehouse": {"reconciled": str(NOW - 72 * HOUR)}}}
    reader.read(old, NOW)
    start = json.loads(source.statements[-1][0])["start"]
    assert datetime.datetime.fromisoformat(start) == NOW - 24 * HOUR
    future = {"sources": {"warehouse": {"reconciled": NOW.isoformat()}}}
    count = len(source.statements)
    assert not reader.read(future, NOW)
    assert len(source.statements) == count


def test_collapse() -> None:
    """Each asset is reconciled once, oldest event first."""
    source = fakes.Logbook(
        fakes.line(REFUNDS.name, NOW - HOUR / 2),
        fakes.line(ORDERS.name, NOW - HOUR),
        fakes.line(ORDERS.name, NOW - 2 * HOUR),
    )
    found = monitor(source).assets({}, NOW)
    assert found == (ORDERS.name, REFUNDS.name)


def test_older() -> None:
    """Events no newer than the state file's times are ignored."""
    state = {
        "sources": {"warehouse": {"reconciled": (NOW - HOUR).isoformat()}},
        "triggered": {"acme.sales.customers": (NOW - HOUR / 3).isoformat()},
    }
    source = fakes.Logbook(
        fakes.line("acme.sales.customers", NOW - HOUR / 2),
        fakes.line(REFUNDS.name, NOW - HOUR / 2),
        fakes.line(ORDERS.name, NOW - HOUR),
        fakes.line(ORDERS.name, NOW - 2 * HOUR),
        fakes.line("lake.events", NOW - 2 * HOUR, source="lake"),
    )
    found = monitor(source).assets(state, NOW)
    assert found == ("lake.events", REFUNDS.name)


def test_parse() -> None:
    """Only well-formed drift lines become events."""
    good = fakes.line(ORDERS.name, NOW)
    assert drift.parse(good) == drift.Event(
        "warehouse", ORDERS.name, None, NOW
    )
    assert drift.parse(json.loads(good)) == drift.parse(good)
    broken = (
        "not json",
        json.dumps({"event": "other", "asset": "x", "at": NOW.isoformat()}),
        json.dumps({"event": "drift", "asset": None, "at": NOW.isoformat()}),
        json.dumps({"event": "drift", "asset": "x", "at": "2026-12-01"}),
        json.dumps({"event": "drift", "asset": "x", "at": 7}),
        json.dumps(["drift"]),
    )
    assert [drift.parse(payload) for payload in broken] == [None] * 6
    source = fakes.Logbook(*broken, good)
    assert monitor(source).read({}, NOW) == (drift.parse(good),)


def test_trigger() -> None:
    """A drift event triggers its asset's reconcile, then not again."""
    with tempfile.TemporaryDirectory() as folder:
        shelf = bundle.Bundle(pathlib.Path(folder))
        shelf.publish([fakes.bound("sales/orders", ORDERS)])
        keeper = watcher.Watcher([fakes.Fake()], shelf, lambda: NOW)
        source = fakes.Logbook(fakes.line(ORDERS.name, NOW - HOUR))
        reader = monitor(source)
        reports = [
            keeper.trigger(asset)
            for asset in reader.assets(watcher.load(keeper.state), NOW)
        ]
        assert [change.asset for change in reports[0].changes] == [ORDERS.name]
        state = watcher.load(keeper.state)
        assert state["triggered"] == {ORDERS.name: NOW.isoformat()}
        assert not reader.assets(state, NOW)
        both = watcher.combine([reports[0], keeper.reconcile()])
        assert len(both.changes) == len(both.dependents) == 1
        assert both.proposals == tuple(dict.fromkeys(both.proposals))
