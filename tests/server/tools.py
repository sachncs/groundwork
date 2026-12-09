# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the tools hide what the caller may not see and bind values."""

import dataclasses
import datetime
import decimal
import pathlib
import tempfile

import pytest

from groundwork.bundle import samples
from groundwork.core import errors
from groundwork.core import values
from groundwork.retrieval import graph
from groundwork.retrieval import search
from groundwork.retrieval import steps as stepping
from groundwork.server import access
from groundwork.server import budget as budgets
from groundwork.server import parameters
from groundwork.server import tools
from groundwork.sources import sqlite
from tests.retrieval import checker as checked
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
        assert isinstance(kit.sources["warehouse"], parameters.Executor)
        with pytest.raises(errors.Denial, match="not found"):
            kit.query(ADA, "warehouse", "SELECT * FROM acme.hr.salaries")
        assert platform.log[-1][0] == "SELECT 7"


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


def budgeted(
    root: pathlib.Path, daily: int, jobs: fakes.Jobs | None = None
) -> tuple[tools.Tools, fakes.Platform, budgets.Memory]:
    """Builds the fake tools under a daily byte budget.

    Args:
        root: An empty folder for the bundle.
        daily: The bytes each caller may bill a day; 0 for no limit.
        jobs: Answers parameterized jobs; a passing one by default.

    Returns:
        The tools, the platform and the meter that counts the bytes.
    """
    meter = budgets.Memory()
    limits = values.Limits(rows=5, bytes=40, budget=daily)
    kit, platform, _ = fakes.toolbox(
        root, jobs, budget=budgets.Budget(limits, meter)
    )
    return kit, platform, meter


def test_charged() -> None:
    """A BigQuery query or metric is charged the bytes it billed."""
    with tempfile.TemporaryDirectory() as folder:
        kit, platform, meter = budgeted(pathlib.Path(folder), 100)
        today = fakes.NOW.date()
        kit.query(ADA, "warehouse", "SELECT 7")
        assert meter.counts == {(ADA.name, today): platform.billed}
        kit.metric(ADA, "metrics/pat", GIVEN)
        assert meter.counts == {(ADA.name, today): platform.billed + 10}
        kit.query(ADA, "logs", 'severity="ERROR"')
        assert meter.spent(ADA.name, today) == platform.billed + 10


def test_spent() -> None:
    """A caller whose day is spent is refused before anything runs."""
    with tempfile.TemporaryDirectory() as folder:
        jobs = fakes.Jobs()
        kit, platform, meter = budgeted(pathlib.Path(folder), 100, jobs)
        meter.spend(ADA.name, fakes.NOW.date(), 100)
        with pytest.raises(errors.Breach, match="daily byte budget.*reached"):
            kit.query(ADA, "warehouse", "SELECT 7")
        with pytest.raises(errors.Breach, match="daily byte budget.*reached"):
            kit.metric(ADA, "metrics/pat", GIVEN)
        assert not platform.log and not jobs.calls
        assert kit.query(ADA, "logs", "x").source == "logs"
        assert kit.query(STRANGER, "warehouse", "SELECT 7").rows == ((7,),)


def test_narrowed() -> None:
    """A statement estimated past what is left of the day never runs."""
    with tempfile.TemporaryDirectory() as folder:
        jobs = fakes.Jobs(size=10)
        kit, platform, meter = budgeted(pathlib.Path(folder), 100, jobs)
        meter.spend(ADA.name, fakes.NOW.date(), 95)
        platform.size = 6
        with pytest.raises(errors.Breach, match="leaves 5 bytes today"):
            kit.query(ADA, "warehouse", "SELECT 7")
        assert not platform.log
        with pytest.raises(errors.Breach, match="leaves 5 bytes today"):
            kit.metric(ADA, "metrics/pat", GIVEN)
        assert [call[3] for call in jobs.calls] == [True]
        platform.size = 50
        meter.counts.clear()
        with pytest.raises(errors.Breach) as caught:
            kit.query(ADA, "warehouse", "SELECT 7")
        assert "budget" not in str(caught.value)
        assert meter.spent(ADA.name, fakes.NOW.date()) == 0


def test_failed() -> None:
    """A statement that fails is charged nothing."""
    with tempfile.TemporaryDirectory() as folder:
        jobs = fakes.Jobs(gone="Not found: Table acme:sales.orders")
        kit, _, meter = budgeted(pathlib.Path(folder), 100, jobs)
        with pytest.raises(errors.Drift):
            kit.metric(ADA, "metrics/pat", GIVEN)
        with pytest.raises(errors.Breach, match="read-only query"):
            kit.query(ADA, "warehouse", "DELETE FROM t")
        assert not meter.counts


def test_rollover() -> None:
    """A new UTC day by the tools' clock starts the budget afresh."""
    with tempfile.TemporaryDirectory() as folder:
        kit, platform, meter = budgeted(pathlib.Path(folder), 100)
        meter.spend(ADA.name, fakes.NOW.date(), 100)
        with pytest.raises(errors.Breach, match="reached"):
            kit.query(ADA, "warehouse", "SELECT 7")
        tomorrow = fakes.NOW + datetime.timedelta(days=1)
        kit.engine.clock = lambda: tomorrow
        assert kit.query(ADA, "warehouse", "SELECT 7").rows == ((7,),)
        assert meter.spent(ADA.name, tomorrow.date()) == platform.billed


def test_unlimited() -> None:
    """A budget of 0 refuses nothing and counts nothing."""
    with tempfile.TemporaryDirectory() as folder:
        kit, platform, meter = budgeted(pathlib.Path(folder), 0)
        platform.billed = 10**15
        for _ in range(3):
            kit.query(ADA, "warehouse", "SELECT 7")
        kit.metric(ADA, "metrics/pat", GIVEN)
        assert len(platform.log) == 3 and not meter.counts


def schema(*rows: tuple[str, str, str, str]) -> str:
    """Writes a table concept's body with a Schema section.

    Args:
        *rows: Each column's name, type, notes and description.

    Returns:
        The body, as a build writes it.
    """
    lines = "\n".join(
        f"| `{name}` | {kind} | {notes} | {said} |"
        for name, kind, notes, said in rows
    )
    return (
        "# Schema\n\n| Column | Type | Notes | Description |\n"
        f"|---|---|---|---|\n{lines}\n"
    )


def stepped(root: pathlib.Path) -> tools.Tools:
    """Builds tools whose tables list their columns, over the fakes.

    Ada may read the orders table, not the salaries table. Orders
    lists salaries, the PAT term and the bonus term as alternatives,
    and joins salaries; a SQLite source named shop sits beside the
    warehouse.

    Args:
        root: An empty folder.

    Returns:
        The tools.
    """
    kit, _, _ = fakes.toolbox(root / "bundle")
    orders = values.Concept(
        path="bigquery/acme/sales/orders",
        kind="BigQuery Table",
        title="Orders",
        body=schema(
            ("id", "INT64", "key", "Order number."),
            ("state", "STRING", "", "Values: open, shipped"),
            ("payee", "STRING", "", "Who is paid."),
        ),
        binding=fakes.binding(fakes.ORDERS),
        extensions={
            graph.ALTERNATIVES: [
                "bigquery/acme/hr/salaries",
                "glossary/pat",
                "glossary/bonus",
            ],
            graph.JOINS: [
                {"column": "payee", "target": fakes.SALARIES, "field": "id"}
            ],
            samples.KEY: {"payee": ["Globex Corp"], "ghost": ["Nobody"]},
        },
    )
    salaries = values.Concept(
        path="bigquery/acme/hr/salaries",
        kind="BigQuery Table",
        title="Salaries",
        body=schema(
            ("id", "STRING", "key", "Who."),
            ("grade", "STRING", "", "Values: senior"),
        ),
        binding=fakes.binding(fakes.SALARIES),
        extensions={samples.KEY: {"grade": ["principal"]}},
    )
    customers = values.Concept(
        path="sqlite/shop/customers",
        kind="SQLite Table",
        title="Customers",
        body=schema(("id", "INTEGER", "key", "Customer number.")),
        binding=values.Binding(source="shop", kind="table", name="customers"),
    )
    concepts = [
        concept
        for concept in fakes.concepts()
        if concept.path not in (orders.path, salaries.path)
    ] + [orders, salaries, customers]
    shop = checked.source(root)
    sources = {**kit.sources, "shop": shop}
    return tools.Tools(
        search.Search(concepts, fakes.clock),
        kit.shelf,
        sources,
        kit.credentials,
        kit.budget,
        access.Access(sources, kit.credentials),
    )


def test_context() -> None:
    """The harness's context shows the caller nothing hidden."""
    asked = "Who is paid, by salary grade, for open orders?"
    with tempfile.TemporaryDirectory() as folder:
        kit = stepped(pathlib.Path(folder))
        every = kit.steps.context(asked).text
        assert 'CREATE TABLE "acme.hr.salaries"' in every
        found = kit.context(ADA, asked)
        assert found.step == "context"
        assert found.text.endswith(f"[context: {found.tokens} tokens]")
        assert found.tokens == len(found.text.split()) <= tools.BUDGET
        assert "## acme.sales.orders\n- `id` (key)" in found.text
        assert (
            'CREATE TABLE "acme.sales.orders" (id INT64, state STRING,'
            " payee STRING, PRIMARY KEY (id));"
        ) in found.text
        for hidden in ("salaries", "grade", "senior", "principal"):
            assert hidden not in found.text
        assert "hidden" not in found.text
        assert kit.context(ADA, "zzz qqq").text.startswith("nothing found")


def test_clamp(monkeypatch: pytest.MonkeyPatch) -> None:
    """The budget a caller asks for is held within LEAST and MOST.

    Args:
        monkeypatch: Records the budget the steps are handed.
    """
    with tempfile.TemporaryDirectory() as folder:
        kit = stepped(pathlib.Path(folder))
        asked: list[int] = []
        run = kit.steps.context

        def record(
            question: str, view: stepping.View, budget: int
        ) -> stepping.Excerpt:
            """Records the budget, then runs the step.

            Args:
                question: The question.
                view: The caller's view.
                budget: The budget handed on.

            Returns:
                The step's excerpt.
            """
            asked.append(budget)
            return run(question, view, budget)

        monkeypatch.setattr(kit.steps, "context", record)
        for budget in (1, 500, 2000, 8000, 10**6):
            found = kit.context(ADA, "open orders", budget)
            assert found.tokens <= max(budget, tools.LEAST)
        kit.context(ADA, "open orders")
        assert asked == [500, 500, 2000, 8000, 8000, tools.BUDGET]
        assert (tools.LEAST, tools.BUDGET, tools.MOST) == (500, 4000, 8000)


def test_steps() -> None:
    """Retrieval's steps show only what the caller may see."""
    with tempfile.TemporaryDirectory() as folder:
        kit = stepped(pathlib.Path(folder))
        reached = kit.expand(ADA, "bigquery/acme/sales/orders").text
        assert "- glossary/pat (Reference) Profit after tax" in reached
        assert "salaries" not in reached and "bonus" not in reached
        for path in ("bigquery/acme/hr/salaries", "nope"):
            with pytest.raises(errors.Denial, match="not found"):
                kit.expand(ADA, path)
        found = kit.values(ADA, "open orders by senior staff").text
        assert "- 'open' -> acme.sales.orders.state (dictionary)" in found
        assert "senior" not in found
        sampled = kit.values(ADA, "paid to Globex Corp by principal staff")
        assert (
            "- 'Globex Corp' -> acme.sales.orders.payee (database)"
            in sampled.text
        )
        assert "principal" not in sampled.text, "a hidden table's sample"
        assert kit.values(ADA, "Nobody").text.startswith("nothing found")
        path = kit.joins(ADA, [fakes.ORDERS, fakes.SALARIES, "ghosts"]).text
        assert "not found: acme.hr.salaries, ghosts" in path
        assert kit.joins(ADA, [fakes.ORDERS]).text.startswith("nothing")
        compiled = kit.check(ADA, "shop", "SELECT nme FROM customers")
        assert "unknown: nme" in compiled.text
        for hidden in (
            "SELECT name FROM sqlite_master",
            "SELECT * FROM orders",
            "WITH c AS (SELECT 1) SELECT * FROM c JOIN secrets",
        ):
            with pytest.raises(errors.Denial):
                kit.check(ADA, "shop", hidden)
        with pytest.raises(errors.Breach, match="read-only query"):
            kit.check(ADA, "shop", "SELECT 1; SELECT 2")
        with pytest.raises(errors.Denial, match="sqlite_master"):
            kit.query(ADA, "shop", "SELECT name FROM sqlite_master")
        named = "WITH c AS (SELECT id FROM customers) SELECT * FROM c"
        assert "compiles" in kit.check(ADA, "shop", named).text
        assert compiled.tokens == len(compiled.text.split())
        for source, reason in (("warehouse", "cannot compile"), ("x", "no")):
            with pytest.raises(errors.Invalid, match=reason):
                kit.check(ADA, source, "SELECT 1")
        closed = tools.Tools(
            kit.engine,
            kit.shelf,
            kit.sources,
            None,
            kit.budget,
            kit.visibility,
        )
        with pytest.raises(errors.Denial, match="credentials"):
            closed.check(ADA, "shop", "SELECT 1")
        assert isinstance(kit.sources["shop"], sqlite.Sqlite)
