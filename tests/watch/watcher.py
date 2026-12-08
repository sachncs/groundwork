# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the watcher end to end over a fake source and a temp bundle."""

import dataclasses
import datetime
import json
import pathlib
import tempfile

import pytest

from groundwork.bundle import bundle
from groundwork.bundle import sketches
from groundwork.bundle import trust
from groundwork.core import errors
from groundwork.core import values
from groundwork.watch import changes
from groundwork.watch import schema
from groundwork.watch import watcher
from tests.watch import fakes

DAY = datetime.timedelta(days=1)
ORDERS = fakes.table("acme.sales.orders", ("id", "INT64"))
CUSTOMERS = fakes.table("acme.sales.customers", ("id", "INT64"))
REFUNDS = fakes.table("acme.sales.refunds", ("code", "STRING"))
CLAIM = {"kind": "unique", "column": "id"}
QUESTIONS = (("top", "SELECT * FROM acme.sales.orders"),)


def concepts() -> list[values.Concept]:
    """Builds the bundle's starting concepts.

    Returns:
        Orders, machine-written with a claim and a lease due soon;
        customers, human-reviewed and linking to orders; refunds; and
        a metric whose computation names orders.
    """
    orders = dataclasses.replace(
        fakes.bound("sales/orders", ORDERS, claims=[CLAIM]),
        body=schema.update("# Orders\n", ORDERS.columns),
        lease=fakes.NOW + DAY,
    )
    customers = dataclasses.replace(
        fakes.bound("sales/customers", CUSTOMERS, human=True),
        body="# Customers\n\nSee [orders](orders.md).\n",
        lease=fakes.NOW + 5 * DAY,
    )
    refunds = fakes.bound("sales/refunds", REFUNDS)
    metric = values.Concept(
        path="metrics/count",
        kind="Attested Computation",
        extensions={"computation": "SELECT COUNT(*) FROM acme.sales.orders"},
    )
    return [orders, customers, refunds, metric]


def watch(root: pathlib.Path, source: fakes.Fake) -> watcher.Watcher:
    """Publishes the starting concepts and builds a watcher over them.

    Args:
        root: The bundle folder.
        source: The fake source.

    Returns:
        The watcher, whose clock reads NOW.
    """
    shelf = bundle.Bundle(root)
    shelf.publish(concepts())
    return watcher.Watcher(
        [source], shelf, lambda: fakes.NOW, questions=QUESTIONS
    )


def test_reconcile() -> None:
    """Facts are written, the rest proposed, log and state recorded."""
    wider = fakes.table("acme.sales.orders", ("id", "INT64"), ("at", "DATE"))
    described = dataclasses.replace(CUSTOMERS, description="People.")
    returns = fakes.table("acme.sales.returns", ("id", "INT64"))
    source = fakes.Fake(wider, described, returns)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        report = watch(root, source).reconcile()
        shelf = bundle.Bundle(root)
        orders = shelf.read("sales/orders")
        refunds = shelf.read("sales/refunds")
        customers = shelf.read("sales/customers")
        log = (root / "log.md").read_text(encoding="utf-8")
        state = json.loads(
            (root / ".groundwork" / "state.json").read_text(encoding="utf-8")
        )
        again = watcher.Watcher([source], shelf, lambda: fakes.NOW).reconcile()
    assert [(c.kind.value, c.asset) for c in report.changes] == [
        ("meaning", "acme.sales.customers"),
        ("structure", "acme.sales.orders"),
        ("removed", "acme.sales.refunds"),
        ("added", "acme.sales.returns"),
    ]
    assert report.facts == ("sales/orders", "sales/refunds")
    assert len(report.proposals) == 2
    affected = {
        path for impact in report.dependents for path in impact.concepts
    }
    asked = {name for impact in report.dependents for name in impact.questions}
    assert {"metrics/count", "sales/customers"} <= affected
    assert "top" in asked
    assert schema.columns(orders.body) == {"id": "INT64", "at": "DATE"}
    assert orders.lease == fakes.NOW + 7 * DAY
    assert source.profiled == ["acme.sales.orders"]
    assert refunds.status is values.Status.DEPRECATED
    assert customers.lease == fakes.NOW + 5 * DAY
    assert trust.tier(customers) is values.Tier.HUMAN
    assert "## 2026-12-01" in log
    assert "- Reconciled warehouse: 4 changes, 2 facts written" in log
    assert "  removed warehouse/acme.sales.refunds" in log
    assert state == {
        "sources": {"warehouse": {"reconciled": fakes.NOW.isoformat()}}
    }
    assert not again.facts
    assert [change.kind.value for change in again.changes] == [
        "meaning",
        "added",
    ]


def test_quiet() -> None:
    """With nothing changed and no lease due, nothing is rewritten."""
    source = fakes.Fake(ORDERS, CUSTOMERS, REFUNDS)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        first = watch(root, source).reconcile()
        before = (root / "sales" / "customers.md").read_text(encoding="utf-8")
        second = watcher.Watcher(
            [source], bundle.Bundle(root), lambda: fakes.NOW
        ).reconcile("warehouse")
        after = (root / "sales" / "customers.md").read_text(encoding="utf-8")
    assert not first.changes
    assert first.facts == ("sales/orders", "sales/refunds")
    assert not second.facts
    assert before == after


def test_broken() -> None:
    """A broken claim makes the concept stale and asks for review."""
    source = fakes.Fake(ORDERS, CUSTOMERS, REFUNDS)
    source.broken[ORDERS.name] = (values.Claim(kind="unique", column="id"),)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        report = watch(root, source).trigger(ORDERS.name)
        orders = bundle.Bundle(root).read("sales/orders")
        refunds = bundle.Bundle(root).read("sales/refunds")
        state = json.loads(
            (root / ".groundwork" / "state.json").read_text(encoding="utf-8")
        )
    [change] = report.changes
    assert change.kind.value == "broken"
    assert report.facts == ("sales/orders",)
    assert orders.lease == fakes.NOW
    assert trust.stale(orders, fakes.NOW + DAY)
    assert [proposal.split(":")[0] for proposal in report.proposals] == [
        "broken"
    ]
    assert refunds.lease is None
    assert state == {"triggered": {ORDERS.name: fakes.NOW.isoformat()}}


def test_trigger() -> None:
    """A targeted reconcile still sees a rename and only proposes it."""
    moved = dataclasses.replace(ORDERS, name="acme.sales.purchases")
    source = fakes.Fake(moved, CUSTOMERS)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        report = watch(root, source).trigger("acme.sales.purchases")
        orders = bundle.Bundle(root).read("sales/orders")
    [change] = report.changes
    assert change.kind.value == "renamed"
    assert change.target == "acme.sales.purchases"
    assert not report.facts
    assert "not applied" in report.proposals[0]
    assert orders.status is values.Status.STABLE
    assert [effect.questions for effect in report.dependents] == [("top",)]


def test_state() -> None:
    """An unreadable or odd cursor state is replaced, not trusted."""
    source = fakes.Fake(ORDERS, CUSTOMERS, REFUNDS)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        file = root / "cursor.json"
        file.write_text("not json", encoding="utf-8")
        shelf = bundle.Bundle(root)
        run = watcher.Watcher([source], shelf, lambda: fakes.NOW, file)
        run.reconcile()
        file.write_text("[1]", encoding="utf-8")
        run.reconcile()
        file.write_text('{"sources": 3, "keep": 1}', encoding="utf-8")
        run.reconcile()
        state = json.loads(file.read_text(encoding="utf-8"))
    assert state == {
        "keep": 1,
        "sources": {"warehouse": {"reconciled": fakes.NOW.isoformat()}},
    }


def test_claims() -> None:
    """Claims are read leniently from the extension."""
    concept = values.Concept(
        path="sales/orders",
        kind="Table",
        extensions={
            watcher.CLAIMS: [
                {"kind": "values", "column": "state", "expected": ["a", 1]},
                {"kind": "freshness", "column": "at", "expected": 3600},
                {"kind": "unique", "column": "id", "expected": None},
                {"kind": "unique"},
                "malformed",
            ]
        },
    )
    assert watcher.claims(concept) == (
        values.Claim(kind="values", column="state", expected=("a", "1")),
        values.Claim(kind="freshness", column="at", expected=("3600",)),
        values.Claim(kind="unique", column="id"),
    )
    odd = values.Concept(path="x", kind="T", extensions={watcher.CLAIMS: 1})
    assert not watcher.claims(odd)


def test_redefined() -> None:
    """A column whose values moved is proposed, with what reads it."""
    before = values.Sketch("id", 3, 0, 3, "a")
    listed = sketches.record([before])
    orders = dataclasses.replace(
        fakes.bound("sales/orders", ORDERS, sketches=listed),
        body=schema.update("# Orders\n", ORDERS.columns),
    )
    customers = dataclasses.replace(
        fakes.bound("sales/customers", CUSTOMERS, sketches=listed),
        lease=fakes.NOW + 5 * DAY,
    )
    source = fakes.Sketching(ORDERS, CUSTOMERS)
    source.sketches[ORDERS.name] = (dataclasses.replace(before, digest="b"),)
    plain = fakes.Fake(ORDERS, CUSTOMERS)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        shelf = bundle.Bundle(root)
        shelf.publish([orders, customers])
        report = watcher.Watcher(
            [source], shelf, lambda: fakes.NOW, questions=QUESTIONS
        ).reconcile()
        kept = shelf.read("sales/orders")
        quiet = watcher.Watcher([plain], shelf, lambda: fakes.NOW).reconcile()
    [change] = report.changes
    assert change.kind is changes.Kind.REDEFINED
    assert change.columns == ("id",)
    assert "id rewritten in place" in change.detail
    assert source.sketched == [ORDERS.name]
    assert report.dependents[0].questions == ("top",)
    assert report.dependents[0].columns == ("acme.sales.orders.id",)
    assert "values of id now mean" in report.proposals[0]
    assert kept.lease is None and not quiet.changes


def test_unknown() -> None:
    """Naming a source the watcher does not hold is refused."""
    with tempfile.TemporaryDirectory() as folder:
        shelf = bundle.Bundle(pathlib.Path(folder))
        run = watcher.Watcher([], shelf, lambda: fakes.NOW)
        with pytest.raises(errors.Invalid):
            run.reconcile("missing")
        report = run.reconcile()
        log = (shelf.root / "log.md").read_text(encoding="utf-8")
    assert not report.facts
    assert "Reconciled no sources: 0 changes" in log


class Local(fakes.Fake):
    """A fake source whose SQL is in the sqlite dialect.

    Attributes:
        dialect: The dialect its statements are written in.
    """

    dialect = "sqlite"


def test_dialect() -> None:
    """Gold SQL is read in the dialect of the changed asset's source."""
    wider = fakes.table("acme.sales.orders", ("id", "INT64"), ("at", "DATE"))
    quoted = (("quoted", 'SELECT "at" FROM acme.sales.orders'),)
    asked = []
    for source in (Local(ORDERS), fakes.Fake(ORDERS)):
        with tempfile.TemporaryDirectory() as folder:
            shelf = bundle.Bundle(pathlib.Path(folder))
            orders = dataclasses.replace(
                fakes.bound("sales/orders", wider),
                body=schema.update("# Orders\n", wider.columns),
            )
            shelf.publish([orders])
            report = watcher.Watcher(
                [source], shelf, lambda: fakes.NOW, questions=quoted
            ).reconcile()
        asked.append([effect.questions for effect in report.dependents])
    assert asked == [[("quoted",)], [()]]
    assert watcher.spoken(fakes.Fake()) == "bigquery"
