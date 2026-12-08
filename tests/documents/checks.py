# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: checks V1 to V7, each with passing and failing facts."""

import dataclasses
import datetime
import decimal
from collections.abc import Mapping, Sequence

import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import checks
from groundwork.documents import normalizer
from tests.documents import fakes

QUARTER = values.Period(
    datetime.date(2025, 10, 1), datetime.date(2025, 12, 31), "Q"
)
YEAR = values.Period(
    datetime.date(2025, 4, 1), datetime.date(2026, 3, 31), "FY"
)


def make(
    line: str,
    value: str,
    period: values.Period = QUARTER,
    scale: str = "units",
    text: str | None = None,
    document: str | None = "new",
) -> values.Fact:
    """Builds a fact; a fact with text cites page one.

    Args:
        line: The canonical line.
        value: The value in base units.
        period: The period.
        scale: The reported scale.
        text: The printed text, if the fact came from a page.
        document: The source document's digest.

    Returns:
        The fact.
    """
    return values.Fact(
        entity="acme",
        basis="consolidated",
        period=period,
        line=line,
        value=decimal.Decimal(value),
        currency="INR",
        scale=scale,
        page=None if text is None else 1,
        text=text,
        document=document,
    )


def run(
    facts: Sequence[values.Fact],
    pages: dict[int, str] | None = None,
    earlier: Sequence[values.Fact] = (),
    xbrl: Sequence[values.Fact] = (),
) -> list[tuple[str, ...]]:
    """Runs the finance pack's checks and lists each fact's reasons.

    Args:
        facts: The facts.
        pages: The page texts.
        earlier: Earlier ledger facts.
        xbrl: XBRL facts.

    Returns:
        The reasons of each fact, in order.
    """
    outcomes = checks.Checks(fakes.kind().rules).run(
        facts, pages or {}, earlier, xbrl
    )
    for outcome in outcomes:
        expected = "review" if outcome.reasons else "validated"
        assert outcome.fact.status == expected
    return [outcome.reasons for outcome in outcomes]


def test_provenance() -> None:
    """V1: the text must be on its page and parse to the value."""
    page = {1: "Profit before tax 1,200 (300) 12 n.a."}
    good = [
        make("pbt", "1200", text="1,200"),
        make("tax", "-300", text="(300)"),
        make("owners", "1200000", scale="lakhs", text="12"),
        make("minority", "5"),
    ]
    assert run(good, page) == [(), (), (), ()]
    bad = [
        make("pbt", "200", text="200"),
        make("tax", "300", text="300"),
        make("pat", "1201", text="1,200"),
        make("owners", "0", text="n.a."),
        make("minority", "7", text="7"),
    ]
    reasons = run(bad, page)
    assert all(reason and reason[0].startswith("V1") for reason in reasons)
    assert run([make("pbt", "7", text="7")], {}) == [
        ("V1: page 1 text is not available",)
    ]


def test_unknown() -> None:
    """A fact whose unit header names no known unit is held."""
    figure = values.Figure(
        label="Profit before tax",
        text="1,200",
        page=1,
        heading="Year ended 31.03.2026",
        unit="(in bushels)",
    )
    kind = fakes.kind()
    facts = normalizer.Normalizer(kind.rules).facts(
        [figure], "acme", "standalone", "INR"
    )
    outcome = checks.Checks(kind.rules).run(facts, {1: "PBT 1,200"})[0]
    assert outcome.fact.status == "review"
    assert outcome.reasons == ("unknown unit: (in bushels)",)
    known = dataclasses.replace(figure, unit="(Rs. in lakhs)")
    facts = normalizer.Normalizer(kind.rules).facts(
        [known], "acme", "standalone", "INR"
    )
    outcome = checks.Checks(kind.rules).run(facts, {1: "PBT 1,200"})[0]
    assert outcome.fact.status == "validated" and not outcome.reasons


def test_arithmetic() -> None:
    """V2: pbt less tax equals pat within one unit of scale."""
    good = [
        make("pbt", "120000000", scale="lakhs"),
        make("tax", "30000000", scale="lakhs"),
        make("pat", "90050000", scale="lakhs"),
    ]
    assert run(good) == [(), (), ()]
    bad = [make("pbt", "1200"), make("tax", "300"), make("pat", "950")]
    assert all(reason and reason[0].startswith("V2") for reason in run(bad))
    alone = [make("pbt", "1200"), make("pat", "950")]
    assert run(alone) == [(), ()]


def test_owners() -> None:
    """V3: owners plus minority equals pat."""
    good = [make("owners", "880"), make("minority", "20"), make("pat", "900")]
    assert run(good) == [(), (), ()]
    bad = [make("owners", "800"), make("minority", "20"), make("pat", "900")]
    assert all(reason and reason[0].startswith("V3") for reason in run(bad))


def test_exceptional() -> None:
    """V4: pbt equals the pre-exceptional profit plus exceptionals."""
    good = [
        make("ordinary", "1000"),
        make("exceptional", "-200"),
        make("associates", "50"),
        make("pbt", "850"),
    ]
    assert run(good) == [(), (), (), ()]
    bad = [
        make("ordinary", "1000"),
        make("exceptional", "200"),
        make("pbt", "1000"),
    ]
    assert all(reason and reason[0].startswith("V4") for reason in run(bad))


def quarters(
    amounts: Sequence[str], derived: bool = False
) -> list[values.Fact]:
    """Builds four quarterly pat facts of the fiscal year.

    Args:
        amounts: The four values, first quarter first.
        derived: True when the fourth quarter is a balancing figure.

    Returns:
        The facts.
    """
    ends = ((2025, 6, 30), (2025, 9, 30), (2025, 12, 31), (2026, 3, 31))
    found: list[values.Fact] = []
    for number, (end, value) in enumerate(zip(ends, amounts)):
        start = normalizer.shift(
            datetime.date(*end) + datetime.timedelta(days=1), 3
        )
        period = values.Period(
            start, datetime.date(*end), "Q", derived and number == 3
        )
        found.append(make("pat", value, period))
    return found


def test_quarters() -> None:
    """V5: quarters sum to the year unless one is derived."""
    year = make("pat", "1000", YEAR)
    assert run([year, *quarters(["250"] * 4)]) == [()] * 5
    bad = run([year, *quarters(["250", "250", "250", "300"])])
    assert all(reason and reason[0].startswith("V5") for reason in bad)
    derived = quarters(["250", "250", "250", "300"], derived=True)
    assert run([year, *derived]) == [()] * 5
    assert run([year, *quarters(["250"] * 3)]) == [()] * 4


def test_restatement() -> None:
    """V6: a value that changed since an earlier filing is held."""
    earlier = [make("pat", "900", document="old")]
    assert run([make("pat", "900")], earlier=earlier) == [()]
    outcome = checks.Checks(fakes.kind().rules).run(
        [make("pat", "950")], {}, earlier
    )[0]
    assert outcome.reasons[0].startswith("V6")
    assert outcome.fact.restated and outcome.fact.status == "review"
    same = [make("pat", "950", document="new")]
    assert run([make("pat", "900")], earlier=same) == [()]


def test_xbrl() -> None:
    """V7: a value must equal the XBRL filing's, when there is one."""
    filed = [make("pat", "900", document=None)]
    assert run([make("pat", "900")], xbrl=filed) == [()]
    reasons = run([make("pat", "905")], xbrl=filed)
    assert reasons[0][0].startswith("V7")
    dollars = dataclasses.replace(
        filed[0], value=decimal.Decimal("11"), currency="USD"
    )
    assert run([make("pat", "900")], xbrl=[*filed, dollars]) == [()]
    assert run([make("pat", "900")], xbrl=[dollars, *filed]) == [()]


def test_conflict() -> None:
    """A line printed twice for a period with two values is held."""
    reasons = run([make("pat", "900"), make("pat", "905")])
    assert all(
        reason and reason[0].startswith("conflict") for reason in reasons
    )
    assert run([make("pat", "900"), make("pat", "900")]) == [(), ()]


def test_malformed() -> None:
    """Malformed identity rules raise Invalid."""
    facts = [make("pat", "900")]
    broken: Sequence[Mapping[str, object]] = (
        {"identities": {}},
        {"identities": ["V2"]},
        {"identities": [{"name": "V2"}]},
        {"identities": [{"name": "V2", "total": "pat", "parts": {"x": 2}}]},
    )
    for rules in broken:
        with pytest.raises(errors.Invalid):
            checks.Checks(rules).run(facts, {})
