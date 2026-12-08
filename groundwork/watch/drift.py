# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Drift: the server's signals that a source no longer matches.

When a data call finds a table or object gone, the server logs one
JSON line, {"event": "drift", "source", "asset", "concept", "at"},
which Cloud Run ships to Cloud Logging. Before its scheduled full
reconcile, the watch job reads those lines back through a Logs source
bound to the service's stdout log, with the filter
jsonPayload.event="drift", inside the configured log window. It keeps
each asset once, drops events no newer than the last reconcile of
their source or the last trigger of their asset in the state file,
and triggers a reconcile of each asset that remains.

A drift line is only a hint: trigger surveys and decides, and the
full reconcile stays the source of truth. Nothing here is pushed to
the watcher; it is read on the watcher's own schedule.

Typical use:

    >>> import datetime
    >>> from groundwork.watch import drift
    >>> at = datetime.datetime(2026, 12, 1, 6,
    ...                        tzinfo=datetime.timezone.utc)
    >>> seen = drift.Event("warehouse", "acme.sales.orders", None, at)
    >>> state = {"sources": {"warehouse":
    ...          {"reconciled": "2026-12-01T00:00:00+00:00"}}}
    >>> drift.assets([seen, seen], state)
    ('acme.sales.orders',)
    >>> drift.assets([seen], {"triggered":
    ...              {"acme.sales.orders": at.isoformat()}})
    ()
"""

import dataclasses
import datetime
import json
from collections.abc import Mapping, Sequence

from groundwork.core import seams
from groundwork.core import values

EVENT = "drift"
LOG = "run.googleapis.com/stdout"
FILTER = 'jsonPayload.event="drift"'
SERVICE = (
    'resource.type="cloud_run_revision"'
    ' AND resource.labels.service_name="{}"'
)
PAYLOAD = "payload"


@dataclasses.dataclass(frozen=True, slots=True)
class Event:
    """One drift line the server logged.

    Attributes:
        source: The source the drift was seen on, or None.
        asset: The asset that no longer matched.
        concept: The concept that may be stale, or None.
        at: When the server saw it, timezone-aware.
    """

    source: str | None
    asset: str
    concept: str | None
    at: datetime.datetime


def moment(text: object) -> datetime.datetime | None:
    """Reads an ISO time with a zone.

    Args:
        text: The time as logged or stored.

    Returns:
        The moment, or None when it is not an ISO time with a zone.
    """
    if not isinstance(text, str):
        return None
    try:
        found = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def parse(payload: object) -> Event | None:
    """Reads one drift line from a log entry's payload.

    Args:
        payload: The entry's JSON payload, as text or a mapping.

    Returns:
        The event, or None when the payload is not a drift line that
        names an asset and a zoned time.
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return None
    if not isinstance(payload, Mapping) or payload.get("event") != EVENT:
        return None
    asset, at = payload.get("asset"), moment(payload.get("at"))
    if not isinstance(asset, str) or not asset or at is None:
        return None
    source, concept = payload.get("source"), payload.get("concept")
    return Event(
        source=source if isinstance(source, str) else None,
        asset=asset,
        concept=concept if isinstance(concept, str) else None,
        at=at,
    )


def cursor(
    state: Mapping[str, object], section: str, key: str | None
) -> datetime.datetime | None:
    """Reads one time from the watcher's state file.

    Args:
        state: The cursor state.
        section: "sources" for full reconciles, whose entries hold a
            "reconciled" time, or "triggered" for targeted ones.
        key: The source or asset name.

    Returns:
        The time, or None when the state holds none.
    """
    found = state.get(section)
    if key is None or not isinstance(found, Mapping):
        return None
    entry = found.get(key)
    if isinstance(entry, Mapping):
        entry = entry.get("reconciled")
    return moment(entry)


def assets(
    events: Sequence[Event], state: Mapping[str, object]
) -> tuple[str, ...]:
    """Lists the assets drift events ask to reconcile, each once.

    An event no newer than its source's last full reconcile, or its
    asset's last trigger, was already covered and is dropped.

    Args:
        events: The drift events, in any order.
        state: The watcher's cursor state.

    Returns:
        The distinct assets, oldest event first.
    """
    found: list[str] = []
    for event in sorted(events, key=lambda each: each.at):
        marks = (
            cursor(state, "sources", event.source),
            cursor(state, "triggered", event.asset),
        )
        if any(mark is not None and event.at <= mark for mark in marks):
            continue
        if event.asset not in found:
            found.append(event.asset)
    return tuple(found)


def since(state: Mapping[str, object]) -> datetime.datetime | None:
    """Finds the earliest full reconcile the state file records.

    Args:
        state: The watcher's cursor state.

    Returns:
        The earliest "reconciled" time of any source, or None.
    """
    found = state.get("sources")
    if not isinstance(found, Mapping):
        return None
    times = [cursor(state, "sources", str(name)) for name in found]
    return min((mark for mark in times if mark is not None), default=None)


class Monitor:
    """Reads the server's drift lines through a Logs source.

    Attributes:
        source: The Logs source bound to the service's stdout log.
        service: The Cloud Run service whose lines are read.
        credentials: The credentials the log query runs with.
        limits: The caps the query obeys; limits.window bounds how
            far back it reads.
    """

    def __init__(
        self,
        source: seams.Source,
        service: str,
        credentials: object,
        limits: values.Limits,
    ) -> None:
        """Prepares the monitor; nothing is read yet.

        Args:
            source: The Logs source bound to the service's stdout log.
            service: The Cloud Run service whose lines are read.
            credentials: The credentials the log query runs with.
            limits: The caps the query obeys.
        """
        self.source = source
        self.service = service
        self.credentials = credentials
        self.limits = limits

    def read(
        self, state: Mapping[str, object], now: datetime.datetime
    ) -> tuple[Event, ...]:
        """Reads the drift lines logged since the last full reconcile.

        The query starts at the state file's earliest full reconcile,
        but never more than limits.window before now.

        Args:
            state: The watcher's cursor state.
            now: The moment of the watch, timezone-aware.

        Returns:
            The drift events found, at most limits.entries of them.

        Raises:
            groundwork.core.errors.Denial: Cloud Logging denied the
                credentials.
            groundwork.core.errors.Breach: The query broke a limit.
        """
        start = now - self.limits.window
        last = since(state)
        if last is not None and last > start:
            start = last
        if start >= now:
            return ()
        statement = json.dumps(
            {
                "filter": f"{SERVICE.format(self.service)} AND {FILTER}",
                "start": start.isoformat(),
                "end": now.isoformat(),
            }
        )
        receipt = self.source.query(statement, self.credentials, self.limits)
        place = (
            receipt.columns.index(PAYLOAD)
            if PAYLOAD in receipt.columns
            else -1
        )
        found = [parse(row[place]) for row in receipt.rows if row]
        return tuple(event for event in found if event is not None)

    def assets(
        self, state: Mapping[str, object], now: datetime.datetime
    ) -> tuple[str, ...]:
        """Lists the assets to reconcile before the full reconcile.

        Args:
            state: The watcher's cursor state.
            now: The moment of the watch, timezone-aware.

        Returns:
            Each asset a fresh drift event names, once.

        Raises:
            groundwork.core.errors.Denial: Cloud Logging denied the
                credentials.
            groundwork.core.errors.Breach: The query broke a limit.
        """
        return assets(self.read(state, now), state)
