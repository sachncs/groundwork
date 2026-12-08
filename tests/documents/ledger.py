# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the ledger's DDL, rows and BigQuery client."""

import dataclasses
import datetime
import decimal
import re
import sys
import types
from collections.abc import Mapping, Sequence

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import ledger
from tests.documents import fakes

STAMP = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
PERIOD = values.Period(
    datetime.date(2025, 4, 1), datetime.date(2026, 3, 31), "FY"
)
FACT = values.Fact(
    entity="acme",
    basis="standalone",
    period=PERIOD,
    line="pat",
    value=decimal.Decimal("90000000.00"),
    currency="INR",
    element="ind-as:ProfitLossForPeriod",
    label="Profit for the year",
    scale="lakhs",
    document="abc",
    page=2,
    text="900.00",
)
DOCUMENT = values.Document(uri="gs://filings/acme.pdf", digest="abc", pages=9)
COLUMN = re.compile(r"^\s+`?([A-Za-z_]+)`?\s+[A-Z]+", re.MULTILINE)


def test_ddl() -> None:
    """Every column the ledger defines is one lowercase word."""
    names: list[str] = []
    for statement in (ledger.ENTITIES, ledger.DOCUMENTS, ledger.FACTS):
        names.extend(COLUMN.findall(statement))
    assert {"entity", "period", "value", "checks", "parent"} <= set(names)
    assert all(re.match(r"^[a-z]+$", name) for name in names)
    for field in ("start", "`end`", "span", "derived", "total", "located"):
        assert field in ledger.FACTS + ledger.DOCUMENTS
    assert "AS pbt" in ledger.STATEMENT and "AS minority" in ledger.STATEMENT
    memory = fakes.Memory()
    ledger.Ledger(memory).create()
    assert memory.statements == list(ledger.DDL)


GUARD = ledger.Policy(
    "published",
    "ledger.facts",
    "entity IN (SELECT entity FROM `ledger.entities` WHERE published)",
    ("group:analysts@example.com", "user:ana@example.com"),
)


def test_policies() -> None:
    """Creating the ledger applies each policy after the DDL."""
    assert "published BOOL" in ledger.ENTITIES
    memory = fakes.Memory()
    ledger.Ledger(memory, policies=(GUARD,)).create()
    assert memory.statements[: len(ledger.DDL)] == list(ledger.DDL)
    assert memory.statements[len(ledger.DDL) :] == [
        "CREATE OR REPLACE ROW ACCESS POLICY published ON `ledger.facts`\n"
        'GRANT TO ("group:analysts@example.com", "user:ana@example.com")\n'
        "FILTER USING (entity IN (SELECT entity FROM `ledger.entities`"
        " WHERE published))"
    ]


@pytest.mark.parametrize(
    "broken",
    [
        dataclasses.replace(GUARD, name="two words"),
        dataclasses.replace(GUARD, table="facts`; SELECT 1; --"),
        dataclasses.replace(GUARD, readers=()),
        dataclasses.replace(GUARD, readers=("analysts@example.com",)),
        dataclasses.replace(GUARD, readers=('group:a")@example.com',)),
        dataclasses.replace(GUARD, filter="TRUE; SELECT 1"),
        dataclasses.replace(GUARD, filter=" "),
    ],
)
def test_ungranted(broken: ledger.Policy) -> None:
    """A malformed policy is refused before any statement runs.

    Args:
        broken: The policy.
    """
    memory = fakes.Memory()
    with pytest.raises(errors.Invalid):
        ledger.Ledger(memory, policies=(GUARD, broken)).create()
    assert not memory.statements


def test_load() -> None:
    """Facts load as rows with their reasons, and read back."""
    memory = fakes.Memory()
    subject = ledger.Ledger(memory, clock=lambda: STAMP)
    held = dataclasses.replace(FACT, status="review")
    assert subject.load("abc", "gemini", []) == 0
    loaded = subject.load("abc", "gemini", [FACT, held], {held: ("V2: x",)})
    assert loaded == 2
    rows = memory.tables["ledger.facts"]
    assert rows[0]["extractor"] == "gemini"
    assert rows[0]["period"] == {
        "start": "2025-04-01",
        "end": "2026-03-31",
        "span": "FY",
        "derived": False,
    }
    assert rows[0]["value"] == "90000000.00" and rows[0]["checks"] == []
    assert rows[1]["checks"] == ["V2: x"]
    assert rows[0]["loaded"] == STAMP.isoformat()
    assert subject.facts("acme", "standalone") == (FACT,)
    assert not subject.facts("acme", "consolidated")


def test_replace() -> None:
    """Loading a document's facts twice leaves one copy of each."""
    memory = fakes.Memory()
    subject = ledger.Ledger(memory, clock=lambda: STAMP)
    other = dataclasses.replace(FACT, document="xyz")
    subject.load("xyz", "gemini", [other])
    subject.load("abc", "gemini", [FACT])
    subject.load("abc", "gemini", [FACT])
    subject.load("abc", "documentai", [FACT])
    keys = [
        (row["document"], row["extractor"])
        for row in memory.tables["ledger.facts"]
    ]
    assert sorted(keys) == [
        ("abc", "documentai"),
        ("abc", "gemini"),
        ("xyz", "gemini"),
    ]
    assert "BEGIN TRANSACTION" in ledger.REPLACE
    assert "DELETE FROM `ledger.facts`" in ledger.REPLACE


def test_record() -> None:
    """A document counts as read only once it is recorded loaded."""
    memory = fakes.Memory()
    subject = ledger.Ledger(memory, clock=lambda: STAMP)
    assert not subject.seen("abc", "gemini")
    subject.record(DOCUMENT, "gemini", [2, 3], "loading")
    assert not subject.seen("abc", "gemini")
    subject.record(DOCUMENT, "gemini", [2, 3], "loaded")
    assert subject.seen("abc", "gemini")
    assert not subject.seen("abc", "documentai")
    for status in ("unlocated", "empty"):
        other = dataclasses.replace(DOCUMENT, digest=status)
        subject.record(other, "gemini", [], status)
        assert subject.seen(status, "gemini")
    row = memory.tables["ledger.documents"][0]
    assert row["pages"] == {"total": 9, "located": [2, 3]}


def test_gaps() -> None:
    """Gaps list reads whose latest status is not loaded."""
    memory = fakes.Memory()
    subject = ledger.Ledger(memory, clock=lambda: STAMP)
    for digest, statuses in (
        ("done", ["loading", "loaded"]),
        ("crash", ["loading"]),
        ("blank", ["unlocated"]),
        ("none", ["loading", "empty"]),
    ):
        document = dataclasses.replace(DOCUMENT, digest=digest)
        for status in statuses:
            subject.record(document, "gemini", [], status)
    found = {gap.document: gap.status for gap in subject.gaps()}
    assert found == {"crash": "loading", "blank": "unlocated", "none": "empty"}
    assert all(gap.uri == DOCUMENT.uri for gap in subject.gaps())
    assert "status != 'loaded'" in ledger.GAPS
    memory.tables["ledger.documents"].append(
        {
            "document": "odd",
            "uri": None,
            "extractor": {"name": "gemini"},
            "status": "empty",
        }
    )
    with pytest.raises(errors.Invalid):
        subject.gaps()


def test_rejected() -> None:
    """A document row BigQuery rejects raises Invalid."""
    memory = fakes.Memory()
    memory.rejections.append({"index": 0, "errors": ["bad"]})
    subject = ledger.Ledger(memory)
    with pytest.raises(errors.Invalid):
        subject.record(DOCUMENT, "gemini", [], "loaded")


def test_decode() -> None:
    """Rows read back from BigQuery become facts, or raise Invalid."""
    row: dict[str, object] = {
        "entity": "acme",
        "basis": "standalone",
        "period": {
            "start": datetime.date(2025, 4, 1),
            "end": "2026-03-31",
            "span": "FY",
            "derived": None,
        },
        "line": "pat",
        "value": decimal.Decimal("5"),
        "currency": "INR",
        "element": None,
        "page": None,
        "document": None,
        "text": None,
    }
    fact = ledger.decode(row)
    assert fact.period == PERIOD and fact.scale == "units"
    assert fact.page is None and fact.document is None
    assert fact.status == "validated"
    with pytest.raises(errors.Invalid):
        ledger.decode({**row, "period": None})
    with pytest.raises(errors.Invalid):
        ledger.decode({**row, "period": {"start": 1}})


class Job:
    """A fake BigQuery query job.

    Attributes:
        rows: The rows its result returns.
    """

    def __init__(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Creates the job.

        Args:
            rows: The rows its result returns.
        """
        self.rows = rows

    def result(self) -> list[types.SimpleNamespace]:
        """Returns rows shaped like BigQuery Row objects.

        Returns:
            Rows with an items method.
        """
        return [
            types.SimpleNamespace(items=dict(row).items) for row in self.rows
        ]


def test_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real client builds typed parameters and inserts JSON.

    Args:
        monkeypatch: Replaces the BigQuery library with a fake.
    """
    configs: list[object] = []

    def query(statement: str, **settings: object) -> Job:
        """Records a query's job configuration and returns a fake job.

        Args:
            statement: The SQL.
            **settings: The keyword arguments, holding job_config.

        Returns:
            The fake job.
        """
        del statement  # Only the configuration matters.
        configs.append(settings["job_config"])
        return Job([{"found": 1}])

    client = types.SimpleNamespace(
        query=query,
        insert_rows_json=lambda table, rows: [],
    )
    module = types.SimpleNamespace(
        Client=lambda project: client,
        QueryJobConfig=lambda **settings: settings["query_parameters"],
        ScalarQueryParameter=lambda *parts: parts,
        ArrayQueryParameter=lambda *parts: parts,
    )
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", module)
    remote = ledger.connect("acme")
    parameters = {
        "text": "x",
        "flag": True,
        "count": 3,
        "ratio": 0.5,
        "amount": decimal.Decimal(1),
        "at": STAMP,
        "day": datetime.date(2026, 1, 1),
        "many": ["a", "b"],
        "none": (),
    }
    assert remote.query("SELECT 1", parameters) == [{"found": 1}]
    config = configs[0]
    assert isinstance(config, list)
    kinds = [parts[1] for parts in config]
    assert kinds == [
        "STRING",
        "BOOL",
        "INT64",
        "FLOAT64",
        "NUMERIC",
        "TIMESTAMP",
        "DATE",
        "STRING",
        "STRING",
    ]
    assert not remote.insert("ledger.facts", [{"a": 1}])
    assert ledger.now().tzinfo is not None
