# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the pipeline end to end with fakes, and its idempotency."""

import dataclasses
import datetime
import decimal
from collections.abc import Callable, Mapping, Sequence

import pytest

from groundwork.core import values
from groundwork.documents import assertions
from groundwork.documents import checks
from groundwork.documents import ledger
from groundwork.documents import locator
from groundwork.documents import normalizer
from groundwork.documents import pipeline
from groundwork.documents.extractors import gemini
from groundwork.sources import xbrl
from tests.documents import fakes

DOCUMENT = values.Document(
    uri="gs://filings/acme.pdf", digest="sha", pages=3, entity="acme"
)
HEADING = "Quarter ended 31.12.2025"
UNIT = "(Rs. in lakhs)"
TEXTS = (
    "Annual report of Acme Limited",
    "Statement of Profit and Loss (Rs. in lakhs)\n"
    f"Particulars {HEADING}\n"
    "Profit before tax 1,200.00\n"
    "Tax expense 300.00\n"
    "Profit for the period 900.00\n"
    "Owners of the company 880.00\n"
    "Non-controlling interests 30.00",
    "Notes to the accounts",
)
LINES = (
    ("Profit before tax", "1,200.00"),
    ("Tax expense", "300.00"),
    ("Profit for the period", "900.00"),
    ("Owners of the company", "880.00"),
    ("Non-controlling interests", "30.00"),
)


def build(
    memory: fakes.Memory,
    filings: Callable[[str], Sequence[values.Fact]] | None = None,
    audit: bool = False,
) -> pipeline.Pipeline:
    """Builds a pipeline over the finance pack with fake backends.

    Args:
        memory: The in-memory ledger client.
        filings: Gives an entity's XBRL facts, if any.
        audit: True to run the pack's checks.sql after loading.

    Returns:
        The pipeline.
    """
    kind = fakes.kind()
    figures = [
        values.Figure(label, text, 2, HEADING, UNIT) for label, text in LINES
    ]
    figures.append(values.Figure("Invented", "9", 3, HEADING, UNIT))
    writer = fakes.Scripted(fakes.reply(figures))
    return pipeline.Pipeline(
        locator=locator.Locator(kind.cues),
        extractor=gemini.Gemini(writer, lambda document: TEXTS),
        normalizer=normalizer.Normalizer(kind.rules),
        checks=checks.Checks(kind.rules),
        ledger=ledger.Ledger(memory),
        schema=kind.schema,
        xbrl=filings,
        audit=assertions.Assertions(memory, kind.checks) if audit else None,
    )


def test_pipeline() -> None:
    """Facts that pass load; facts that fail are held with reasons."""
    memory = fakes.Memory()
    result = build(memory).run(DOCUMENT, TEXTS, "acme", "consolidated", "INR")
    assert not result.skipped and result.status == "loaded"
    assert [fact.line for fact in result.loaded] == ["pbt", "tax"]
    assert [fact.line for fact in result.held] == ["pat", "owners", "minority"]
    assert all(fact.document == "sha" for fact in result.loaded)
    assert result.loaded[0].value == decimal.Decimal("120000000")
    assert result.loaded[0].period.end == datetime.date(2025, 12, 31)
    assert all(
        result.reasons[fact][0].startswith("V3") for fact in result.held
    )
    statuses = [row["status"] for row in memory.tables["ledger.facts"]]
    assert statuses == ["validated", "validated", "review", "review", "review"]
    documents = memory.tables["ledger.documents"]
    assert [row["status"] for row in documents] == ["loading", "loaded"]
    assert documents[1]["pages"] == {"total": 3, "located": [2]}


def test_idempotent() -> None:
    """A document read once by an extractor is skipped after that."""
    memory = fakes.Memory()
    subject = build(memory)
    subject.run(DOCUMENT, TEXTS, "acme", "consolidated", "INR")
    rows = len(memory.tables["ledger.facts"])
    again = subject.run(DOCUMENT, TEXTS, "acme", "consolidated", "INR")
    assert again.skipped and not again.loaded and not again.held
    assert again.status == "skipped"
    assert len(memory.tables["ledger.facts"]) == rows
    assert len(memory.tables["ledger.documents"]) == 2


class Crashing(fakes.Memory):
    """A ledger that fails once, after the facts load.

    Recording a document as "loaded" raises the first time, as if the
    process died between loading the facts and recording the read.

    Attributes:
        crashed: True once the crash has happened.
    """

    def __init__(self) -> None:
        """Creates the ledger, not yet crashed."""
        super().__init__()
        self.crashed = False

    def insert(
        self, table: str, rows: Sequence[Mapping[str, object]]
    ) -> list[object]:
        """Appends rows, failing on the first "loaded" record.

        Args:
            table: The table.
            rows: The rows.

        Returns:
            The rejections, empty when the rows were kept.

        Raises:
            RuntimeError: The simulated crash.
        """
        if not self.crashed and rows and rows[0].get("status") == "loaded":
            self.crashed = True
            raise RuntimeError("crash")
        return super().insert(table, rows)


def test_crash() -> None:
    """A rerun after a crash before recording never duplicates facts."""
    memory = Crashing()
    subject = build(memory)
    with pytest.raises(RuntimeError):
        subject.run(DOCUMENT, TEXTS, "acme", "consolidated", "INR")
    rows = len(memory.tables["ledger.facts"])
    assert rows == len(LINES)
    statuses = [row["status"] for row in memory.tables["ledger.documents"]]
    assert statuses == ["loading"]
    gaps = subject.ledger.gaps()
    assert [(gap.extractor, gap.status) for gap in gaps] == [
        ("gemini", "loading")
    ]
    result = subject.run(DOCUMENT, TEXTS, "acme", "consolidated", "INR")
    assert not result.skipped
    assert len(memory.tables["ledger.facts"]) == rows
    keys = [
        (row["line"], row["period"], row["document"], row["extractor"])
        for row in memory.tables["ledger.facts"]
    ]
    assert len(set(map(str, keys))) == rows
    statuses = [row["status"] for row in memory.tables["ledger.documents"]]
    assert statuses == ["loading", "loading", "loaded"]
    assert not subject.ledger.gaps()
    assert subject.run(DOCUMENT, TEXTS, "acme", "consolidated", "INR").skipped


def test_unlocated() -> None:
    """A document with no statement pages is recorded, not extracted."""
    memory = fakes.Memory()
    subject = build(memory)
    blank = ("Cover", "Directors' report")
    result = subject.run(DOCUMENT, blank, "acme", "consolidated", "INR")
    assert result == pipeline.Result(status="unlocated")
    assert "ledger.facts" not in memory.tables
    assert memory.tables["ledger.documents"][0]["status"] == "unlocated"
    gaps = subject.ledger.gaps()
    assert [(gap.document, gap.status) for gap in gaps] == [
        ("sha", "unlocated")
    ]
    assert subject.run(DOCUMENT, blank, "acme", "consolidated", "INR").skipped


def test_sources() -> None:
    """Earlier filings (V6) and XBRL (V7) hold disagreeing facts."""
    memory = fakes.Memory()
    first = build(memory).run(DOCUMENT, TEXTS, "acme", "consolidated", "INR")
    pbt, tax = first.loaded
    filed = dataclasses.replace(tax, value=tax.value + 1000000, document=None)
    later = dataclasses.replace(DOCUMENT, digest="later")
    texts = (TEXTS[0], TEXTS[1].replace("1,200.00", "1,250.00"), TEXTS[2])
    subject = build(memory, filings=lambda entity: [filed])
    subject = dataclasses.replace(
        subject,
        extractor=gemini.Gemini(
            fakes.Scripted(
                fakes.reply(
                    [
                        values.Figure(
                            "Profit before tax", "1,250.00", 2, HEADING, UNIT
                        ),
                        values.Figure(
                            "Tax expense", "300.00", 2, HEADING, UNIT
                        ),
                    ]
                )
            ),
            lambda document: texts,
        ),
    )
    result = subject.run(later, texts, "acme", "consolidated", "INR")
    reasons = {fact.line: result.reasons[fact] for fact in result.held}
    assert reasons["pbt"][0].startswith("V6")
    assert reasons["tax"][0].startswith("V7")
    assert all(fact.line != pbt.line or fact.restated for fact in result.held)
    assert memory.tables["ledger.documents"][-1]["status"] == "loaded"


def test_empty() -> None:
    """Located pages with no figures are recorded empty, once."""
    memory = fakes.Memory()
    subject = dataclasses.replace(
        build(memory),
        extractor=gemini.Gemini(
            fakes.Scripted(fakes.reply([])), lambda document: TEXTS
        ),
    )
    result = subject.run(DOCUMENT, TEXTS, "acme", "consolidated", "INR")
    assert result == pipeline.Result(status="empty")
    assert not memory.tables["ledger.facts"]
    statuses = [row["status"] for row in memory.tables["ledger.documents"]]
    assert statuses == ["loading", "empty"]
    assert [gap.status for gap in subject.ledger.gaps()] == ["empty"]
    assert subject.run(DOCUMENT, TEXTS, "acme", "consolidated", "INR").skipped


def test_audit() -> None:
    """A failing checks.sql assertion holds the facts it names."""
    row = {
        "entity": "acme",
        "basis": "consolidated",
        "line": "pbt",
        "period": {"start": "2025-10-01", "end": "2025-12-31", "span": "Q"},
    }
    memory = fakes.Violations({"line = 'tax'": [row]})
    result = build(memory, audit=True).run(
        DOCUMENT, TEXTS, "acme", "consolidated", "INR"
    )
    assert [fact.line for fact in result.loaded] == ["tax"]
    held = {fact.line: result.reasons[fact] for fact in result.held}
    assert held["pbt"] == (
        "V2: pbt less tax differs from pat by more than one unit",
    )
    assert held["pat"][0].startswith("V3")
    assert memory.parameters == [{"document": "sha"}]
    rows = {row["line"]: row for row in memory.tables["ledger.facts"]}
    assert len(memory.tables["ledger.facts"]) == len(LINES)
    assert rows["pbt"]["status"] == "review"
    assert rows["pbt"]["checks"] == list(held["pbt"])
    assert rows["tax"]["status"] == "validated"
    statuses = [row["status"] for row in memory.tables["ledger.documents"]]
    assert statuses == ["loading", "loaded"]


def test_holds() -> None:
    """Assertions that hold leave the loaded facts as they were."""
    memory = fakes.Violations({})
    result = build(memory, audit=True).run(
        DOCUMENT, TEXTS, "acme", "consolidated", "INR"
    )
    assert [fact.line for fact in result.loaded] == ["pbt", "tax"]
    replaced = [
        statement
        for statement in memory.statements
        if statement == ledger.REPLACE
    ]
    assert len(replaced) == 1
    queries = {found.query for found in assertions.parse(fakes.kind().checks)}
    ran = [
        statement for statement in memory.statements if statement in queries
    ]
    assert len(ran) == len(queries) == 4


def test_filings() -> None:
    """An XBRL source's filed facts are compared with the document's."""
    period = {"start": "2025-10-01", "end": "2025-12-31", "fp": "Q3"}

    def fetch(entity: str) -> dict[str, object]:
        """Gives the entity's filed facts: tax differs, pbt agrees.

        Args:
            entity: The entity identifier.

        Returns:
            The companyfacts document.
        """
        assert entity == "acme"
        filed = {"filed": "2026-02-01", "fy": 2026, **period}
        return {
            "facts": {
                "ind-as": {
                    "ProfitBeforeTax": {
                        "units": {
                            "INR": [{"val": 120000000, **filed}],
                            "USD": [{"val": 1, **filed}],
                        }
                    },
                    "TaxExpense": {
                        "units": {"INR": [{"val": 31000000, **filed}]}
                    },
                }
            }
        }

    source = xbrl.Xbrl(
        "filings",
        fetch,
        ["acme"],
        {"pbt": "ind-as:ProfitBeforeTax", "tax": "ind-as:TaxExpense"},
    )
    memory = fakes.Memory()
    result = build(memory, filings=source.facts).run(
        DOCUMENT, TEXTS, "acme", "consolidated", "INR"
    )
    reasons = {fact.line: result.reasons.get(fact) for fact in result.held}
    assert "pbt" in [fact.line for fact in result.loaded]
    assert reasons["tax"] == ("V7: XBRL reports 31000000, not 30000000.00",)
    standalone = build(fakes.Memory(), filings=source.facts).run(
        DOCUMENT, TEXTS, "acme", "standalone", "INR"
    )
    assert "tax" in [fact.line for fact in standalone.loaded]
