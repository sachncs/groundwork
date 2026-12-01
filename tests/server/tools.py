# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tests: the tools hide what the caller may not see and bind values."""

import dataclasses
import decimal
import pathlib
import tempfile

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import parameters
from groundwork.server import tools
from tests.server import fakes

ADA = fakes.ADA
STRANGER = values.Principal(name="eve@example.com")
GIVEN = {"entities": ["acme", "globex"], "basis": "standalone"}


def test_hidden() -> None:
    """Hidden concepts are absent from search and related, not found."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        found = [hit.path for hit in kit.search(ADA, "profit", limit=99)]
        assert "glossary/pat" in found
        assert "bigquery/acme/hr/salaries" not in found
        assert "glossary/bonus" not in found
        assert kit.search(ADA, "acme.hr.salaries") == []
        linked = [link.path for link in kit.related(ADA, "glossary/pat")]
        assert linked == ["metrics/pat", "bigquery/acme/sales/orders"]
        for path in ("bigquery/acme/hr/salaries", "glossary/bonus", "nope"):
            with pytest.raises(errors.Denial, match="not found"):
                kit.concept(ADA, path)
            with pytest.raises(errors.Denial, match="not found"):
                kit.related(ADA, path)
        hidden = str(
            pytest.raises(
                errors.Denial, kit.concept, ADA, "glossary/bonus"
            ).value
        )
        missing = str(
            pytest.raises(
                errors.Denial, kit.concept, ADA, "glossary/none"
            ).value
        )
        assert hidden.replace("bonus", "none") == missing
        hr = dataclasses.replace(ADA, groups=("hr",))
        assert kit.concept(hr, "glossary/bonus").path == "glossary/bonus"


def test_concept() -> None:
    """A concept reads with frontmatter, tier, binding and conflicts."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        page = kit.concept(ADA, "/bigquery/acme/sales/legacy.md")
        assert page.path == "bigquery/acme/sales/legacy"
        assert page.frontmatter["title"] == "Orders (legacy notes)"
        assert page.binding == fakes.binding(fakes.ORDERS)
        assert page.tier is values.Tier.UNVERIFIED
        assert page.status is values.Status.DRAFT
        assert not page.stale
        assert page.conflicts == ("bigquery/acme/sales/orders",)
        assert kit.concept(ADA, "metrics/pat").tier is values.Tier.HUMAN
        assert not kit.concept(ADA, "glossary/pat").conflicts
        assert not kit.header("missing/file")


def test_untitled() -> None:
    """An unbound concept without a title has no conflicts."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        bare = values.Concept(path="glossary/bare", kind="Reference")
        assert not kit.conflicts(ADA, bare)


def test_metric() -> None:
    """A metric binds its parameters and never formats them into SQL."""
    with tempfile.TemporaryDirectory() as folder:
        jobs = fakes.Jobs()
        kit, _, _ = fakes.toolbox(pathlib.Path(folder), jobs)
        hostile = {**GIVEN, "basis": "x' OR '1'='1"}
        outcome = kit.metric(ADA, "metrics/pat", hostile)
        assert outcome.attested
        assert outcome.rows == ((decimal.Decimal("1234.50"),),)
        assert outcome.columns == ("pat",)
        assert outcome.tier is values.Tier.HUMAN
        assert outcome.parameters["scale"] == 1
        assert [receipt.job for receipt in outcome.receipts] == [
            "run",
            "check",
        ]
        statements = [call[0] for call in jobs.calls]
        assert statements == [
            fakes.COMPUTATION,
            fakes.COMPUTATION,
            fakes.ATTESTER,
            fakes.ATTESTER,
        ]
        assert all("OR" not in statement for statement in statements)
        bound = {found.name: found for found in jobs.calls[1][1]}
        assert set(bound) == {"basis", "entities"}
        assert bound["basis"].value == "x' OR '1'='1"
        assert bound["entities"] == parameters.Parameter(
            "entities", "STRING", ("acme", "globex"), True
        )
        assert jobs.calls[2][1] == ()
        assert {call[2] for call in jobs.calls} == {f"credentials:{ADA.name}"}
        assert outcome.receipts[0].statement == fakes.COMPUTATION


def test_attester() -> None:
    """A failing or empty attester marks the result not attested."""
    for verdict in (False, None, "yes"):
        with tempfile.TemporaryDirectory() as folder:
            jobs = fakes.Jobs(verdict=verdict)
            kit, _, _ = fakes.toolbox(pathlib.Path(folder), jobs)
            outcome = kit.metric(ADA, "metrics/pat", GIVEN)
            assert not outcome.attested
            assert outcome.rows == ((decimal.Decimal("1234.50"),),)
    assert not tools.passes(values.Receipt(source="w", statement="s"))


def test_unattested() -> None:
    """A metric without an attester or runtime is never attested."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        kit, _, _ = fakes.toolbox(root)
        metric = kit.engine.concepts["metrics/pat"]
        bare = {**metric.extensions}
        del bare["attester"]
        kit.engine.concepts["metrics/pat"] = dataclasses.replace(
            metric, extensions=bare
        )
        outcome = kit.metric(ADA, "metrics/pat", GIVEN)
        assert not outcome.attested and len(outcome.receipts) == 1
        bare = {**metric.extensions}
        del bare["runtime"]
        kit.engine.concepts["metrics/pat"] = dataclasses.replace(
            metric, extensions=bare
        )
        assert not kit.metric(ADA, "metrics/pat", GIVEN).attested


def test_refusals() -> None:
    """Missing parameters and malformed metrics are refused."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        jobs = fakes.Jobs()
        kit, _, _ = fakes.toolbox(root, jobs)
        with pytest.raises(errors.Invalid, match="missing parameters: basis"):
            kit.metric(ADA, "metrics/pat", {"entities": ["acme"]})
        with pytest.raises(errors.Invalid, match="unknown parameters"):
            kit.metric(ADA, "metrics/pat", {**GIVEN, "end": "2026-03-31"})
        with pytest.raises(errors.Invalid, match="not a metric"):
            kit.metric(ADA, "glossary/pat", {})
        with pytest.raises(errors.Denial, match="not found"):
            kit.metric(ADA, "glossary/bonus", {})
        assert not jobs.calls
        metric = kit.engine.concepts["metrics/pat"]
        cases = (
            ({"runtime": "spark"}, "not supported"),
            ({"computation": None}, "no computation"),
            ({"computation": "../../secret.sql"}, "not SQL in the bundle"),
            ({"computation": "pat.md"}, "not SQL in the bundle"),
            ({"computation": ".hidden.sql"}, "not SQL in the bundle"),
            ({"computation": "https://x/pat.sql"}, "not SQL in the bundle"),
            ({"computation": "gone.sql"}, "cannot read"),
            ({"source": "logs"}, "no source runs"),
        )
        for change, message in cases:
            kit.engine.concepts["metrics/pat"] = dataclasses.replace(
                metric, extensions={**metric.extensions, **change}
            )
            with pytest.raises(errors.Invalid, match=message):
                kit.metric(ADA, "metrics/pat", GIVEN)


def test_escape() -> None:
    """A SQL link that leaves the bundle by a symlink is refused."""
    with (
        tempfile.TemporaryDirectory() as folder,
        tempfile.TemporaryDirectory() as other,
    ):
        root = pathlib.Path(folder)
        kit, _, _ = fakes.toolbox(root)
        outside = pathlib.Path(other) / "secret.sql"
        outside.write_text("SELECT 1", encoding="utf-8")
        (root / "metrics" / "link.sql").symlink_to(outside)
        metric = kit.engine.concepts["metrics/pat"]
        with pytest.raises(errors.Invalid, match="not SQL in the bundle"):
            kit.script(metric, "link.sql")
        assert kit.script(metric, "/metrics/pat.sql") == fakes.COMPUTATION


def test_source() -> None:
    """A metric finds its source by binding, key or sole executor."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        metric = kit.engine.concepts["metrics/pat"]
        assert kit.executor(metric).name == "warehouse"
        named = dataclasses.replace(
            metric, extensions={**metric.extensions, "source": "warehouse"}
        )
        assert kit.executor(named).name == "warehouse"
        bound = dataclasses.replace(metric, binding=fakes.binding("x.y.z"))
        assert kit.executor(bound).name == "warehouse"
        kit.sources["second"] = kit.sources["warehouse"]
        with pytest.raises(errors.Invalid, match="no source runs"):
            kit.executor(metric)


def test_query() -> None:
    """Query routes to the named source as the caller."""
    with tempfile.TemporaryDirectory() as folder:
        kit, platform, logbook = fakes.toolbox(pathlib.Path(folder))
        receipt = kit.query(ADA, "logs", 'severity="ERROR"')
        assert receipt.source == "logs"
        assert logbook.calls == [
            ('severity="ERROR"', "credentials:ada@example.com")
        ]
        receipt = kit.query(ADA, "warehouse", "SELECT 7")
        assert receipt.source == "warehouse" and receipt.rows == ((7,),)
        assert platform.log == [("SELECT 7", "credentials:ada@example.com")]
        with pytest.raises(errors.Invalid, match="no source named"):
            kit.query(ADA, "nowhere", "SELECT 1")


def test_ungranted() -> None:
    """A caller without credentials sees no bound concept or data."""
    with tempfile.TemporaryDirectory() as folder:
        issuer = fakes.Issuer(denied=(STRANGER.name,))
        kit, _, _ = fakes.toolbox(pathlib.Path(folder), issuer=issuer)
        found = [hit.path for hit in kit.search(STRANGER, "orders")]
        assert found == []
        with pytest.raises(errors.Denial, match="not granted"):
            kit.query(STRANGER, "logs", "x")
        kit.credentials = None
        with pytest.raises(errors.Denial, match="no credentials"):
            kit.query(ADA, "logs", "x")


def test_about() -> None:
    """About reports the SHA, OKF version and what the caller sees."""
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        kit, _, _ = fakes.toolbox(root)
        summary = kit.about(ADA)
        assert summary.okf == "0.3"
        assert len(summary.sha) == 64 and summary.sha == kit.sha
        assert summary.counts == {
            "concepts": 4,
            "metrics": 1,
            "human": 2,
            "machine": 0,
            "unverified": 2,
            "draft": 1,
            "deprecated": 0,
            "stale": 0,
        }
        assert tools.digest(root) == kit.sha
        (root / "metrics" / "pat.sql").write_text("SELECT 2", encoding="utf-8")
        assert tools.digest(root) != kit.sha
        (root / "index.md").unlink()
        assert kit.version() == ""


def test_stale() -> None:
    """A gone table answers with a stale hint naming what it may."""
    with tempfile.TemporaryDirectory() as folder:
        kit, _, _ = fakes.toolbox(pathlib.Path(folder))
        gone = fakes.Gone("Not found: Table acme:sales.orders was not found")
        kit.sources["warehouse"] = gone
        statement = "SELECT * FROM `acme.sales.orders`"
        caught = pytest.raises(
            errors.Drift, kit.query, ADA, "warehouse", statement
        ).value
        assert "may be stale" in str(caught)
        assert "'bigquery/acme/sales/orders'" in str(caught)
        assert (caught.source, caught.asset, caught.concept) == (
            "warehouse",
            fakes.ORDERS,
            "bigquery/acme/sales/orders",
        )
        gone.message = "Not found: Dataset acme:hr"
        statement = "SELECT * FROM acme.hr.salaries"
        caught = pytest.raises(
            errors.Drift, kit.query, ADA, "warehouse", statement
        ).value
        assert "a concept may be stale" in str(caught)
        assert "salaries" not in str(caught)
        assert caught.concept == "bigquery/acme/hr/salaries"
        statement = "SELECT * FROM acme.hr.salaries, acme.sales.orders"
        caught = pytest.raises(
            errors.Drift, kit.query, ADA, "warehouse", statement
        ).value
        assert (caught.asset, caught.concept) == (None, None)


def test_drifted() -> None:
    """A metric whose table is gone says the metric may be stale."""
    with tempfile.TemporaryDirectory() as folder:
        jobs = fakes.Jobs(gone="Not found: Table acme:sales.orders")
        kit, _, _ = fakes.toolbox(pathlib.Path(folder), jobs)
        caught = pytest.raises(
            errors.Drift, kit.metric, ADA, "metrics/pat", GIVEN
        ).value
        assert "concept 'metrics/pat' may be stale" in str(caught)
        assert (caught.source, caught.asset, caught.concept) == (
            "warehouse",
            fakes.ORDERS,
            "metrics/pat",
        )
