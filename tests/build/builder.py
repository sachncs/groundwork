# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the build end to end, on a fake source and a temp bundle."""

import datetime
import pathlib
import sqlite3
import tempfile
from collections.abc import Callable, Mapping, Sequence

import pytest

from groundwork.build import builder
from groundwork.build import discovery
from groundwork.build import drafts
from groundwork.build import joins
from groundwork.build import mining
from groundwork.bundle import bundle
from groundwork.bundle import definition
from groundwork.bundle import samples
from groundwork.bundle import sketches
from groundwork.bundle import validation
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.packs import pack
from groundwork.retrieval import search
from groundwork.sources import sqlite
from tests.build import fakes

ORDERS = "bigquery/acme/sales/orders"
CUSTOMERS = "bigquery/acme/sales/customers"
REVIEWED = """---
type: BigQuery Table
title: Orders
description: Reviewed by a person.
generated: {by: groundwork/gemini-x, at: 2026-11-01T00:00:00Z}
verified:
  - {by: human:ana, at: 2026-11-02T00:00:00Z}
x-owner: ana
---
# Orders

Written by hand.
"""
MACHINE = """---
type: BigQuery Table
title: Orders
generated: {by: groundwork/gemini-x, at: 2026-11-01T00:00:00Z}
x-owner: ana
---
# Orders
"""


def make(
    root: pathlib.Path,
    sources: Sequence[seams.Source],
    scribe: fakes.Scribe | None = None,
    clock: Callable[[], datetime.datetime] = fakes.clock,
) -> builder.Builder:
    """Builds a builder over a temp bundle.

    Args:
        root: The bundle folder.
        sources: The sources.
        scribe: The writer; a fresh Scribe when not given.
        clock: The drafter's clock.

    Returns:
        The builder.
    """
    drafter = drafts.Drafter(scribe or fakes.Scribe(), "groundwork", clock)
    return builder.Builder(
        sources,
        drafter,
        joins.Joiner,
        bundle.Bundle(root),
        validation.validate,
    )


def plant(root: pathlib.Path, path: str, text: str) -> pathlib.Path:
    """Writes a file into the bundle.

    Args:
        root: The bundle folder.
        path: The concept ID.
        text: The file text.

    Returns:
        The file.
    """
    file = root / (path + ".md")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


def test_build() -> None:
    """A build writes valid drafts with bindings and joins."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = fakes.Warehouse(fakes.sales())
        report = make(root, [source]).build("warehouse", fakes.NOW)
        assert report.clean(), report
        assert not report.problems
        assert report.written == (CUSTOMERS, ORDERS)
        assert report.calls == 2
        shelf = bundle.Bundle(root)
        orders = shelf.read(ORDERS)
        assert orders.status is values.Status.DRAFT
        assert orders.binding is not None
        assert orders.binding.fingerprint == source.fingerprint(
            source.assets[1]
        )
        assert orders.links == (CUSTOMERS,)
        assert orders.extensions[joins.EXTENSION] == [
            {
                "column": "customer_id",
                "target": "acme.sales.customers",
                "field": "id",
                "origin": "declared",
            }
        ]
        assert "Built 2 concepts from warehouse." in (
            (root / "log.md").read_text(encoding="utf-8")
        )
        assert (root / "bigquery" / "index.md").is_file()


def test_human() -> None:
    """A human-reviewed concept is kept as is, with a proposed diff."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        file = plant(root, ORDERS, REVIEWED)
        source = fakes.Warehouse(fakes.sales())
        report = make(root, [source]).build()
        assert file.read_text(encoding="utf-8") == REVIEWED
        assert report.kept == (ORDERS,)
        assert report.written == (CUSTOMERS,)
        (proposal,) = report.proposals
        assert proposal.path == ORDERS
        assert "-description: Reviewed by a person." in proposal.diff
        assert "+description: Drafted text." in proposal.diff
        assert report.clean()


def test_preserved() -> None:
    """Unknown keys survive a rebuild, and no-op rebuilds keep dates."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        plant(root, ORDERS, MACHINE)
        source = fakes.Warehouse(fakes.sales())
        make(root, [source]).build()
        shelf = bundle.Bundle(root)
        first = shelf.read(ORDERS)
        assert first.extensions["x-owner"] == "ana"
        assert first.generated == values.Event(
            "groundwork/gemini-x", fakes.NOW
        )
        text = shelf.file(ORDERS).read_text(encoding="utf-8")
        report = make(root, [source], clock=lambda: fakes.LATER).build()
        assert report.written == (CUSTOMERS, ORDERS)
        assert shelf.file(ORDERS).read_text(encoding="utf-8") == text
        assert shelf.read(ORDERS).generated == first.generated


def test_failures() -> None:
    """Failures are listed per step and the rest is still built."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        broken = fakes.Warehouse([], "broken", errors.Denial("no access"))
        source = fakes.Warehouse(fakes.sales())
        scribe = fakes.Scribe(broken=["acme.sales.customers"])
        report = make(root, [broken, source], scribe).build(builder.ALL)
        steps = [(failure.source, failure.step) for failure in report.failures]
        assert steps == [("broken", "survey"), ("warehouse", "draft")]
        assert "Denial: no access" in report.failures[0].message
        assert report.written == (CUSTOMERS, ORDERS)
        plain = bundle.Bundle(root).read(CUSTOMERS)
        assert plain.status == values.Status.DRAFT
        assert "# Schema" in plain.body
        assert not report.clean()


class Unprinted(fakes.Warehouse):
    """A source whose fingerprints fail."""

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Fails.

        Args:
            asset: The asset.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("metadata unavailable")


def test_unprinted() -> None:
    """A table whose fingerprint fails is still written, unprinted."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        report = make(root, [Unprinted(fakes.sales())]).build()
        assert {failure.step for failure in report.failures} == {"fingerprint"}
        assert report.written == (CUSTOMERS, ORDERS)
        binding = bundle.Bundle(root).read(ORDERS).binding
        assert binding is not None and binding.fingerprint is None


class Faulty(joins.Joiner):
    """A joiner whose every join fails."""

    def join(
        self, asset: values.Asset, assets: Sequence[values.Asset]
    ) -> joins.Outcome:
        """Fails.

        Args:
            asset: The child asset.
            assets: Every asset of the source.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("profile unavailable")


def test_joins() -> None:
    """A failed join step is listed and the concept still written."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = fakes.Warehouse(fakes.sales())
        build = make(root, [source])
        build.joiner = Faulty
        report = build.build()
        assert [failure.step for failure in report.failures] == [
            "joins",
            "joins",
        ]
        assert report.written == (CUSTOMERS, ORDERS)


def test_publish() -> None:
    """Repeated paths and unwritable files are publish failures."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        twins = [
            values.Asset("warehouse", "acme.sales.orders", "table"),
            values.Asset("warehouse", "acme/sales/orders", "table"),
        ]
        report = make(root, [fakes.Warehouse(twins)]).build()
        assert report.written == (ORDERS,)
        assert [failure.step for failure in report.failures] == ["publish"]
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        (root / "bigquery").write_text("not a folder", encoding="utf-8")
        report = make(root, [fakes.Warehouse(fakes.sales()[:1])]).build()
        assert not report.written
        assert [failure.step for failure in report.failures] == ["publish"]


def test_choose() -> None:
    """A build covers one named source or all; unknown names fail."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        first = fakes.Warehouse([], "first")
        second = fakes.Warehouse([], "second")
        build = make(root, [second, first])
        assert build.choose(None) == [first, second]
        assert build.choose("all") == [first, second]
        assert build.choose("second") == [second]
        with pytest.raises(errors.Invalid, match="no source"):
            build.build("third")


def test_clean() -> None:
    """Validation errors make a report unclean; warnings do not."""
    warning = validation.warning("a.md", "link", "broken")
    error = validation.error("a.md", "syntax", "bad")
    assert builder.Report(problems=(warning,)).clean()
    assert not builder.Report(problems=(warning, error)).clean()


def test_concept() -> None:
    """Merging keeps a fresh draft as is when nothing was there."""
    fresh = values.Concept(path=ORDERS, kind="BigQuery Table")
    assert builder.merge(fresh, None) is fresh
    assert builder.describe(ValueError("x")) == "ValueError: x"


def test_unplaced() -> None:
    """An asset with no usable concept ID is a listed draft failure."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        nameless = values.Asset("warehouse", "..", "table")
        report = make(root, [fakes.Warehouse([nameless])]).build()
        assert [failure.step for failure in report.failures] == ["draft"]
        assert "no concept ID" in report.failures[0].message


STATEMENTS = (
    "SELECT SUM(amount) FROM `acme.sales.orders` WHERE region = 'north'",
    "SELECT SUM(amount) FROM `acme.sales.orders` WHERE region = 'south'",
    "SELECT COUNT(*) FROM `acme.sales.orders` WHERE amount > 42",
)


def statements() -> Sequence[str]:
    """Returns raw query history that holds literals.

    Returns:
        The statements.
    """
    return STATEMENTS


def metered(
    root: pathlib.Path,
    source: seams.Source,
    scribe: seams.Writer,
    reader: Callable[[], Sequence[str]] = statements,
    check: Callable[[str], bool] | None = None,
) -> builder.Builder:
    """Builds a builder with query history enabled for one source.

    Args:
        root: The bundle folder.
        source: The source.
        scribe: The writer.
        reader: Returns the source's raw query history.
        check: Checks a normalized statement's names, if given.

    Returns:
        The builder.
    """
    return builder.Builder(
        [source],
        drafts.Drafter(scribe, "groundwork", fakes.clock),
        joins.Joiner,
        bundle.Bundle(root),
        validation.validate,
        steps={source.name: builder.Steps(builder.History(reader, check))},
    )


def test_off() -> None:
    """Without history, no metric is drafted and no history is read."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        scribe = fakes.Scribe()
        report = make(root, [fakes.Warehouse([])], scribe).build()
        assert report.metrics == 0
        assert not scribe.prompts
        assert not (root / "metrics").exists()


def test_metrics() -> None:
    """History becomes unattested drafts; the writer sees no literal."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        scribe = fakes.Scribe()
        source = fakes.Warehouse([])
        report = metered(root, source, scribe).build()
        assert report.clean(), report
        assert report.written == ("metrics/metric-1", "metrics/metric-2")
        assert report.metrics == 2
        assert report.calls == 2
        assert report.unchecked == report.written
        assert not report.checked
        for prompt in scribe.prompts:
            for literal in ("north", "south", "42"):
                assert literal not in prompt
        shelf = bundle.Bundle(root)
        concept = shelf.read("metrics/metric-1")
        assert concept.kind == "Attested Computation"
        assert concept.status is values.Status.DRAFT
        assert concept.generated == values.Event(
            "groundwork/gemini-x", fakes.NOW
        )
        assert concept.extensions["runtime"] == "bigquery"
        assert concept.extensions["computation"] == "metric-1.sql"
        assert "attester" not in concept.extensions
        assert definition.KEY not in concept.extensions
        text = shelf.file("metrics/metric-1").read_text(encoding="utf-8")
        assert "attester" not in text.split("---")[1]
        sql = (root / "metrics" / "metric-1.sql").read_text(encoding="utf-8")
        assert sql == (
            "SELECT SUM(amount) FROM `acme.sales.orders` WHERE region = ?\n"
        )


def test_lineage() -> None:
    """A drafted definition records the columns its SQL reads."""
    orders = values.Asset(
        source="warehouse",
        name="acme.sales.orders",
        kind="table",
        columns=(
            values.Column("amount", "NUMERIC"),
            values.Column("region", "STRING"),
        ),
    )
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = fakes.Warehouse([orders])
        report = metered(root, source, fakes.Scribe()).build()
        assert report.clean(), report
        assert report.metrics == 2
        shelf = bundle.Bundle(root)
        summed = shelf.read("metrics/metric-2")
        counted = shelf.read("metrics/metric-3")
        text = shelf.file("metrics/metric-2").read_text(encoding="utf-8")
    found = definition.recorded(summed)
    assert found is not None
    assert found.tables == ("acme.sales.orders",)
    assert found.aggregated == ("acme.sales.orders.amount",)
    assert found.filtered == ("acme.sales.orders.region",)
    assert definition.bindings(summed) == (
        values.Binding("warehouse", "table", "acme.sales.orders"),
    )
    assert definition.recorded(counted) is not None
    assert "x-groundwork-lineage:\n  source: warehouse\n" in text


def resolves(statement: str) -> bool:
    """Checks a statement's names against a pretend catalog.

    Args:
        statement: The normalized statement.

    Returns:
        False for COUNT statements, whose names do not resolve.
    """
    return "COUNT" not in statement


def test_checked() -> None:
    """A check gates each shape; unresolved names are listed."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        scribe = fakes.Scribe()
        source = fakes.Warehouse([])
        report = metered(root, source, scribe, check=resolves).build()
        assert report.written == ("metrics/metric-1",)
        assert report.checked == ("metrics/metric-1",)
        assert not report.unchecked
        assert report.calls == 1
        assert len(scribe.prompts) == 1
        (failure,) = report.failures
        assert (failure.step, failure.message) == (
            "metrics",
            "names do not resolve",
        )
        assert "COUNT" in failure.asset
        assert not (root / "metrics" / "metric-2.md").exists()


class Fixed:
    """A writer that names every metric the same.

    Attributes:
        name: The model identifier.
        reply: The reply to every prompt.
    """

    def __init__(self, reply: str) -> None:
        """Creates the writer.

        Args:
            reply: The reply to every prompt.
        """
        self.name = "gemini-x"
        self.reply = reply

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Returns the fixed reply.

        Args:
            prompt: The prompt.
            schema: The schema.

        Returns:
            The reply.
        """
        del prompt, schema
        return self.reply


def test_broken() -> None:
    """History, naming, repeats and SQL files fail visibly."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = fakes.Warehouse([])

        def unreadable() -> Sequence[str]:
            """Fails to read history.

            Raises:
                RuntimeError: Always.
            """
            raise RuntimeError("no JOBS access")

        report = metered(root, source, fakes.Scribe(), unreadable).build()
        assert [failure.step for failure in report.failures] == ["history"]
        same = Fixed('{"name": "Orders total", "description": "Sum."}')
        report = metered(root, source, same).build()
        assert report.written == ("metrics/orders-total",)
        assert "repeats" in report.failures[0].message
        nameless = Fixed('{"name": "", "description": "Sum."}')
        report = metered(root, source, nameless).build()
        assert "named no metric" in report.failures[0].message
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        (root / "metrics" / "metric-1.sql").mkdir(parents=True)
        report = metered(root, source, fakes.Scribe()).build()
        assert [failure.step for failure in report.failures] == ["publish"]
        assert report.metrics == 2


SHOP = """
CREATE TABLE regions (id INTEGER PRIMARY KEY, label TEXT);
CREATE TABLE customers (
    id INTEGER PRIMARY KEY, name TEXT, status INTEGER, pan TEXT,
    is_member INTEGER, region INTEGER REFERENCES regions (id)
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY, customer INTEGER REFERENCES customers (id),
    amount REAL, tax REAL, state TEXT
);
INSERT INTO regions VALUES (1, 'North'), (2, 'South');
INSERT INTO customers VALUES
    (1, 'Ana', 1, 'ABCDE1234F', 1, 1), (2, 'Ben', 0, 'x', 0, 2);
INSERT INTO orders VALUES (1, 1, 10, 1, 'D'), (2, 2, 20, 2, 'O');
"""
STATUS = 'column,description,values\nstatus,Status.,"1 = active, 0 = gone"\n'
PAST = (
    mining.Entry(
        "How many active customers are there?",
        "SELECT COUNT(*) FROM customers WHERE status = 1",
        "active customers refers to status = 1",
    ),
    mining.Entry(
        "Which active customers live in the north?",
        "SELECT c.name FROM customers c JOIN regions r ON c.region = r.id"
        " WHERE c.region = 1 AND r.label = 'North'",
        "active customers refers to region = 1",
    ),
    mining.Entry(
        "Count the customers of region 1",
        "SELECT COUNT(*) FROM customers WHERE region = 1",
    ),
    mining.Entry(
        "What is the gross value of each order?",
        "SELECT amount + tax FROM orders",
        "gross value = amount + tax",
    ),
    mining.Entry(
        "List each order with its gross value",
        "SELECT id, amount + tax FROM orders",
    ),
    mining.Entry(
        "Orders of the customer with card ABCDE1234F",
        "SELECT o.id FROM orders o JOIN customers c ON o.customer = c.id"
        " WHERE c.name = 'ABCDE1234F'",
    ),
    mining.Entry(
        "Customers by tax number",
        "SELECT name FROM customers WHERE pan = 'x'",
        "pan refers to the tax number",
    ),
    mining.Entry("Unreadable", "SELECT nothing FROM nowhere"),
)


def shop(folder: pathlib.Path) -> sqlite.Sqlite:
    """Builds a small shop database with a data dictionary.

    Args:
        folder: Where the database goes.

    Returns:
        The source bound to it.
    """
    connection = sqlite3.connect(folder / "shop.sqlite")
    connection.executescript(SHOP)
    connection.commit()
    connection.close()
    (folder / "descriptions").mkdir()
    (folder / "descriptions" / "customers.csv").write_text(
        STATUS, encoding="utf-8"
    )
    return sqlite.Sqlite("shop", str(folder / "shop.sqlite"))


def discovering(
    root: pathlib.Path, source: seams.Source, steps: builder.Steps
) -> builder.Builder:
    """Builds a builder whose source runs the given optional steps.

    The finance pack comes in, so its rules mark the pan column
    sensitive and its patterns redact what looks like a PAN.

    Args:
        root: The bundle folder.
        source: The source.
        steps: Its optional steps.

    Returns:
        The builder.
    """
    rules = pack.Pack.load(
        pathlib.Path(__file__).resolve().parents[2] / "packs" / "finance"
    )
    return builder.Builder(
        [source],
        drafts.Drafter(fakes.Scribe(), "groundwork", fakes.clock, (rules,)),
        joins.Joiner,
        bundle.Bundle(root),
        validation.validate,
        steps={source.name: steps},
    )


def past() -> Sequence[mining.Entry]:
    """Returns the shop's past questions.

    Returns:
        The entries.
    """
    return PAST


def test_discovered() -> None:
    """Both steps write definitions that retrieval finds."""
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        root = home / "bundle"
        source = shop(home)
        steps = builder.Steps(past=past, dictionary=True)
        report = discovering(root, source, steps).build()
        assert report.clean(), report
        assert report.calls == 3
        found = set(report.discovered)
        assert {
            "definitions/shop/active-customers",
            "definitions/shop/gross-value",
            "definitions/shop/gone-customers",
            "definitions/shop/member-customers",
            "definitions/shop/customers-and-regions",
        } <= found
        assert set(report.written) >= found
        shelf = bundle.Bundle(root)
        concepts = {concept.path: concept for concept in shelf.load()}
        assert not any(
            "North" in str(concepts[path].extensions["computation"])
            for path in found
        )
        regions = concepts["bigquery/regions"]
        assert "- `regions.label = 'North'`" in regions.body
        assert "north" in regions.tags
        assert "gross value" in concepts["bigquery/orders"].tags
        assert "definitions/shop/active-customers-2" not in found
        first = concepts["definitions/shop/active-customers"]
        assert discovery.ALTERNATIVES not in first.extensions
        assert "customers rows where customers.region = 1" in first.body
        assert "- `customers.region = 1`: active customers (2)" in (
            concepts["bigquery/customers"].body
        )
        assert first.extensions["runtime"] == "sqlite"
        assert definition.origin(first) == "shop"
        assert first.status is values.Status.DRAFT
        assert first.generated is not None
        assert first.generated.by == "groundwork/discovery"
        engine = search.Search(list(concepts.values()))
        hits = {hit.path for hit in engine.find("active customers")}
        assert {first.path, "bigquery/customers"} <= hits
        texts = [
            file.read_text(encoding="utf-8")
            for file in root.rglob("*")
            if file.is_file()
        ]
        assert not any("ABCDE1234F" in text for text in texts)
        assert not any(
            "pan" in str(concepts[path].extensions["computation"])
            for path in found
        )
        before = {
            file: file.read_bytes()
            for file in root.rglob("definitions/**/*.md")
        }
        again = discovering(root, source, steps).build()
        assert again.clean(), again
        assert set(again.discovered) == found
        assert {
            file: file.read_bytes()
            for file in root.rglob("definitions/**/*.md")
        } == before


def test_switched() -> None:
    """Mining and the dictionary step each run alone."""
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        source = shop(home)
        alone = builder.Steps(dictionary=True)
        report = discovering(home / "one", source, alone).build()
        assert report.clean(), report
        assert "definitions/shop/member-customers" in report.discovered
        assert "definitions/shop/gross-value" not in report.discovered
        mined = builder.Steps(past=past)
        report = discovering(home / "two", source, mined).build()
        assert report.clean(), report
        assert "definitions/shop/gross-value" in report.discovered
        assert "definitions/shop/member-customers" not in report.discovered
        report = discovering(home / "three", source, builder.Steps()).build()
        assert not report.discovered


def test_undiscovered() -> None:
    """A failing step is reported and the other still runs."""
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        source = shop(home)

        def lost() -> Sequence[mining.Entry]:
            """Fails to read the past questions.

            Raises:
                errors.Invalid: Always.
            """
            raise errors.Invalid("no history file")

        steps = builder.Steps(past=lost, dictionary=True)
        report = discovering(home / "bundle", source, steps).build()
        assert [failure.step for failure in report.failures] == ["discovery"]
        assert "definitions/shop/member-customers" in report.discovered


class Unprofiled(sqlite.Sqlite):
    """A SQLite source whose profile breaks outside the error family."""

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Breaks.

        Args:
            asset: The table.
            claims: The claims.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(f"cannot profile {asset.name}")


def test_unprofiled() -> None:
    """A dictionary step that breaks is reported, mining still runs."""
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        shop(home)
        source = Unprofiled("shop", str(home / "shop.sqlite"))
        steps = builder.Steps(past=past, dictionary=True)
        report = discovering(home / "bundle", source, steps).build()
        assert "discovery" in {failure.step for failure in report.failures}
        assert "definitions/shop/gross-value" in report.discovered


def test_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    """A definition whose ID another concept holds is not written.

    Args:
        monkeypatch: Places every definition at an asset's ID.
    """

    def clash(found: Sequence[discovery.Finding], source: str) -> list[str]:
        """Places every finding at the customers table's concept ID.

        Args:
            found: The findings.
            source: The source's name.

        Returns:
            The same ID for each finding.
        """
        del source  # Unused: every finding clashes.
        return ["bigquery/customers"] * len(found)

    monkeypatch.setattr(discovery, "place", clash)
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        source = shop(home)
        steps = builder.Steps(past=past)
        report = discovering(home / "bundle", source, steps).build()
        assert not report.discovered
        assert {failure.message for failure in report.failures} == {
            "bigquery/customers repeats"
        }


class Unsketched(sqlite.Sqlite):
    """A SQLite source whose sketch breaks outside the error family."""

    def sketch(self, asset: values.Asset) -> list[values.Sketch]:
        """Breaks.

        Args:
            asset: The table.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(f"cannot sketch {asset.name}")


def test_sketched() -> None:
    """Tables record their columns' sketches, never a sensitive one."""
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        source = shop(home)
        steps = builder.Steps(sketch=True)
        report = discovering(home / "on", source, steps).build()
        customers = bundle.Bundle(home / "on").read("bigquery/customers")
        recorded = sketches.recorded(customers)
        assert report.clean()
        assert "pan" not in recorded and "name" in recorded
        assert recorded["status"].distinct == 2
        report = discovering(home / "off", source, builder.Steps()).build()
        plain = bundle.Bundle(home / "off").read("bigquery/customers")
        assert sketches.KEY not in plain.extensions
        broken = Unsketched("shop", str(home / "shop.sqlite"))
        report = discovering(home / "broken", broken, steps).build()
        kept = bundle.Bundle(home / "broken").read("bigquery/customers")
        assert "sketch" in {failure.step for failure in report.failures}
        assert sketches.KEY not in kept.extensions


def test_unsketchable() -> None:
    """A source that cannot sketch is never asked to."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = fakes.Warehouse(fakes.sales())
        built = builder.Builder(
            [source],
            drafts.Drafter(fakes.Scribe(), "groundwork", fakes.clock),
            joins.Joiner,
            bundle.Bundle(root),
            validation.validate,
            steps={source.name: builder.Steps(sketch=True)},
        )
        report = built.build()
        assert report.clean()
        assert all(
            sketches.KEY not in concept.extensions
            for concept in bundle.Bundle(root).load()
        )


class Unsampled(sqlite.Sqlite):
    """A SQLite source whose samples break outside the error family."""

    def samples(self, asset: values.Asset, limit: int) -> dict[str, list[str]]:
        """Breaks.

        Args:
            asset: The table.
            limit: The most values per column.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(f"cannot sample {asset.name} for {limit}")


class Secret(sqlite.Sqlite):
    """A SQLite source whose every sampled value looks like a PAN."""

    def samples(self, asset: values.Asset, limit: int) -> dict[str, list[str]]:
        """Samples one value a pack's pattern redacts.

        Args:
            asset: The table.
            limit: The most values per column.

        Returns:
            One column holding one PAN.
        """
        del asset, limit
        return {"name": ["ABCDE1234F"]}


def test_sampled() -> None:
    """Tables record their text values, never sensitive or redacted."""
    with tempfile.TemporaryDirectory() as folder:
        home = pathlib.Path(folder)
        source = shop(home)
        connection = sqlite3.connect(home / "shop.sqlite")
        connection.execute(
            "INSERT INTO customers VALUES (3, 'QWERT5678Z', 1, 'y', 0, 1)"
        )
        connection.commit()
        connection.close()
        steps = builder.Steps(samples=True)
        report = discovering(home / "on", source, steps).build()
        shelf = bundle.Bundle(home / "on")
        customers = shelf.read("bigquery/customers")
        assert report.clean()
        assert samples.recorded(customers) == {"name": ["Ana", "Ben"]}
        assert samples.recorded(shelf.read("bigquery/regions")) == {
            "label": ["North", "South"]
        }
        text = "".join(
            path.read_text(encoding="utf-8")
            for path in (home / "on").rglob("*.md")
        )
        assert "QWERT5678Z" not in text and "ABCDE1234F" not in text
        report = discovering(home / "off", source, builder.Steps()).build()
        plain = bundle.Bundle(home / "off").read("bigquery/customers")
        assert samples.KEY not in plain.extensions
        broken = Unsampled("shop", str(home / "shop.sqlite"))
        report = discovering(home / "broken", broken, steps).build()
        kept = bundle.Bundle(home / "broken").read("bigquery/customers")
        assert "sample" in {failure.step for failure in report.failures}
        assert samples.KEY not in kept.extensions
        secret = Secret("shop", str(home / "shop.sqlite"))
        report = discovering(home / "secret", secret, steps).build()
        hushed = bundle.Bundle(home / "secret").read("bigquery/customers")
        assert report.clean() and samples.KEY not in hushed.extensions


def test_unsamplable() -> None:
    """A source that cannot sample is never asked to."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        source = fakes.Warehouse(fakes.sales())
        built = builder.Builder(
            [source],
            drafts.Drafter(fakes.Scribe(), "groundwork", fakes.clock),
            joins.Joiner,
            bundle.Bundle(root),
            validation.validate,
            steps={source.name: builder.Steps(samples=True)},
        )
        assert built.build().clean()
        assert all(
            samples.KEY not in concept.extensions
            for concept in bundle.Bundle(root).load()
        )
