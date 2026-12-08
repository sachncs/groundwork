# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the XBRL source, on canned companyfacts documents."""

import datetime
import decimal
from typing import Any

import httpx
import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import xbrl
from tests.conformance import sources

ELEMENTS = {
    "pat": "us-gaap:ProfitLoss",
    "tax": "us-gaap:IncomeTaxExpenseBenefit",
    "minority": "us-gaap:MinorityInterestNetIncome",
}


def entry(
    start: str | None, end: str, value: int, part: str, filed: str
) -> dict[str, Any]:
    """Builds one companyfacts entry.

    Args:
        start: The first day, or None for an instant.
        end: The last day.
        value: The reported value.
        part: The fiscal period, such as "Q1" or "FY".
        filed: The filing date.

    Returns:
        The entry.
    """
    found: dict[str, Any] = {
        "end": end,
        "val": value,
        "fy": int(filed[:4]),
        "fp": part,
        "form": "10-K" if part == "FY" else "10-Q",
        "filed": filed,
        "accn": f"0000-{filed}",
    }
    if start:
        found["start"] = start
    return found


DOCUMENT = {
    "entityName": "Acme Corp",
    "facts": {
        "us-gaap": {
            "ProfitLoss": {
                "label": "Profit or loss",
                "units": {
                    "USD": [
                        entry(
                            "2024-01-01", "2024-12-31", 100, "FY", "2025-02-01"
                        ),
                        entry(
                            "2024-01-01", "2024-12-31", 110, "FY", "2026-02-01"
                        ),
                        entry(
                            "2025-01-01", "2025-03-31", 30, "Q1", "2025-05-01"
                        ),
                        entry(
                            "2025-01-01", "2025-06-30", 55, "Q2", "2025-08-01"
                        ),
                        entry(
                            "2025-01-01", "2025-09-30", 80, "Q3", "2025-11-01"
                        ),
                        entry(None, "2025-09-30", 999, "Q3", "2025-11-01"),
                    ]
                },
            },
            "IncomeTaxExpenseBenefit": {
                "units": {
                    "USD": [
                        entry(
                            "2024-01-01", "2024-12-31", 20, "FY", "2025-02-01"
                        )
                    ]
                }
            },
        }
    },
}


def fetch(entity: str) -> dict[str, Any]:
    """Returns the canned document for any entity.

    Args:
        entity: The entity identifier.

    Returns:
        The document; entity 0002 reports nothing.
    """
    return DOCUMENT if entity == "0001" else {"entityName": "Empty"}


def source() -> xbrl.Xbrl:
    """Builds a source bound to two entities.

    Returns:
        The source.
    """
    return xbrl.Xbrl("filings", fetch, ["0002", "0001"], ELEMENTS)


def test_conformance() -> None:
    """The XBRL source honours the Source contract."""
    writes = ["DELETE 0001", "facts", "facts 0003", "facts 0001 extra"]
    sources.verify(source(), object(), writes)


def test_mapping() -> None:
    """Lines must be canonical and elements qualified."""
    with pytest.raises(errors.Invalid):
        xbrl.Xbrl("filings", fetch, [], {"revenue": "us-gaap:Revenues"})
    with pytest.raises(errors.Invalid):
        xbrl.Xbrl("filings", fetch, [], {"pat": "ProfitLoss"})


def test_survey() -> None:
    """Survey lists each entity with the lines it reports."""
    assets = source().survey()
    assert [asset.name for asset in assets] == ["0001", "0002"]
    first = assets[0]
    assert first.kind == "document"
    assert first.description == "Acme Corp"
    assert [column.name for column in first.columns] == ["pat", "tax"]
    assert first.columns[0].description == "us-gaap:ProfitLoss"
    assert assets[1].columns == ()


def test_facts() -> None:
    """Facts map elements to lines on a consolidated basis."""
    facts = source().facts("0001")
    assert [(fact.line, fact.period.span) for fact in facts] == [
        ("pat", "FY"),
        ("pat", "Q"),
        ("pat", "H"),
        ("pat", "9M"),
        ("tax", "FY"),
    ]
    year = facts[0]
    assert year == values.Fact(
        entity="0001",
        basis="consolidated",
        period=values.Period(
            start=datetime.date(2024, 1, 1),
            end=datetime.date(2024, 12, 31),
            span="FY",
        ),
        line="pat",
        value=decimal.Decimal("110"),
        currency="USD",
        element="us-gaap:ProfitLoss",
        label="ProfitLoss",
        restated=True,
    )
    assert not facts[1].restated
    assert facts[4].value == decimal.Decimal("20")


def test_span() -> None:
    """Spans follow the period's length, then the fiscal period."""
    day = datetime.date
    assert xbrl.span(day(2025, 1, 1), day(2025, 3, 31), "Q1") == "Q"
    assert xbrl.span(day(2025, 1, 1), day(2025, 6, 30), "Q2") == "H"
    assert xbrl.span(day(2025, 1, 1), day(2025, 9, 30), "Q3") == "9M"
    assert xbrl.span(day(2025, 1, 1), day(2025, 12, 31), "Q4") == "FY"
    assert xbrl.span(day(2025, 1, 1), day(2025, 2, 15), "Q1") == "Q"
    assert xbrl.span(day(2025, 1, 1), day(2025, 2, 15), "H1") == "H"
    assert xbrl.span(day(2025, 1, 1), day(2025, 2, 15), "FY") == "FY"
    with pytest.raises(errors.Invalid):
        xbrl.span(day(2025, 1, 1), day(2025, 2, 15), "")


def test_query() -> None:
    """A facts statement returns rows capped at limits.rows."""
    receipt = source().query("facts 0001", object(), values.Limits(rows=2))
    assert receipt.columns == xbrl.COLUMNS
    assert receipt.rows[0] == (
        "0001",
        "consolidated",
        "pat",
        "2024-01-01",
        "2024-12-31",
        "FY",
        decimal.Decimal("110"),
        "USD",
        "us-gaap:ProfitLoss",
        True,
    )
    assert len(receipt.rows) == 2
    assert receipt.numbers() == (110.0, 30.0)


def test_authorize() -> None:
    """Only bound entities are readable."""
    subject = source()
    bound = values.Asset(source="filings", name="0001", kind="document")
    other = values.Asset(source="filings", name="0003", kind="document")
    assert subject.authorize(bound, object())
    assert not subject.authorize(other, object())


def test_profile() -> None:
    """Profile counts facts and dates the latest filing."""
    subject = source()
    asset = values.Asset(source="filings", name="0001", kind="document")
    year = values.Claim(kind="freshness", column="filed", expected=("1",))
    result = subject.profile(asset, [year])
    assert result.rows == 5
    assert result.modified == datetime.datetime(
        2026, 2, 1, tzinfo=datetime.timezone.utc
    )
    assert result.broken == (year,)
    forever = values.Claim(
        kind="freshness", column="filed", expected=("999999999",)
    )
    assert not subject.profile(asset, [forever]).broken
    with pytest.raises(errors.Invalid):
        subject.profile(asset, [values.Claim("unique", "pat")])


def test_fingerprint() -> None:
    """A newly reported line changes the structure hash."""
    subject = source()
    first = subject.fingerprint(subject.survey()[0])
    wider = xbrl.Xbrl(
        "filings",
        fetch,
        ["0001"],
        ELEMENTS | {"pbt": "us-gaap:IncomeTaxExpenseBenefit"},
    )
    second = wider.fingerprint(wider.survey()[0])
    assert first.structure != second.structure
    assert first.identity == second.identity


URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{entity}.json"
AGENT = "Acme Finance ops@acme.example"


def test_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """Build fetches over HTTPS, naming the caller in User-Agent.

    Args:
        monkeypatch: Routes httpx clients to a fake transport.
    """
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        """Answers 0001 with the canned document, others with 404.

        Args:
            request: The request.

        Returns:
            The response.
        """
        requests.append(request)
        if request.url.path.endswith("CIK0001.json"):
            return httpx.Response(200, json=DOCUMENT)
        return httpx.Response(404)

    transport = httpx.MockTransport(respond)
    original = httpx.Client

    def client(**options: Any) -> httpx.Client:
        """Builds a real client over the fake transport.

        Args:
            **options: The options the source passes.

        Returns:
            The client.
        """
        return original(**(options | {"transport": transport}))

    monkeypatch.setattr(httpx, "Client", client)
    subject = xbrl.Xbrl.build("filings", ["0001"], ELEMENTS, URL, AGENT)
    assert [fact.line for fact in subject.facts("0001")][:1] == ["pat"]
    assert len(subject.facts("0001")) == 5
    assert not subject.facts("0002")
    assert str(requests[0].url) == URL.replace("{entity}", "0001")
    assert requests[0].headers["User-Agent"] == AGENT
    assert subject.entities == ("0001",)


def test_remote() -> None:
    """Failed or malformed replies are invalid, never empty facts."""
    replies = iter([httpx.Response(500), httpx.Response(200, json=[1, 2])])
    remote = xbrl.Remote(
        URL, AGENT, httpx.MockTransport(lambda request: next(replies))
    )
    for _ in range(2):
        with pytest.raises(errors.Invalid):
            remote.fetch("0001")
    escaped: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        """Records the requested path.

        Args:
            request: The request.

        Returns:
            An empty document.
        """
        escaped.append(request.url.raw_path.decode())
        return httpx.Response(200, json={})

    xbrl.Remote(URL, AGENT, httpx.MockTransport(record)).fetch("a/b")
    assert escaped == ["/api/xbrl/companyfacts/CIKa%2Fb.json"]


def test_settings() -> None:
    """Build needs an HTTPS template with {entity} and a contact."""
    for url, agent in (
        ("https://data.sec.gov/api/xbrl/companyfacts.json", AGENT),
        ("http://data.sec.gov/{entity}.json", AGENT),
        (URL, "  "),
    ):
        with pytest.raises(errors.Invalid):
            xbrl.Xbrl.build("filings", ["0001"], ELEMENTS, url, agent)
    with pytest.raises(errors.Invalid):
        xbrl.Xbrl.build("filings", [], {"pat": "ProfitLoss"}, URL, AGENT)
