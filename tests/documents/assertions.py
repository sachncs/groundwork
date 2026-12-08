# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a pack's checks.sql run against the loaded ledger."""

import datetime
import decimal
import pytest

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import assertions
from tests.documents import fakes

QUARTER = values.Period(
    datetime.date(2025, 10, 1), datetime.date(2025, 12, 31), "Q"
)


def make(line: str, status: str = "validated") -> values.Fact:
    """Builds a fact of the quarter.

    Args:
        line: The canonical line.
        status: The fact's status.

    Returns:
        The fact.
    """
    return values.Fact(
        entity="acme",
        basis="consolidated",
        period=QUARTER,
        line=line,
        value=decimal.Decimal("100"),
        currency="INR",
        document="sha",
        status=status,
    )


def test_parse() -> None:
    """The finance pack's checks.sql gives V2 to V5 as queries."""
    found = assertions.parse(fakes.kind().checks)
    assert [found.reason.split(":")[0] for found in found] == [
        "V2",
        "V3",
        "V4",
        "V5",
    ]
    assert all(found.query.lstrip().startswith("WITH") for found in found)
    assert all("ASSERT" not in found.query for found in found)
    assert all(
        found.query.count("(") == found.query.count(")") for found in found
    )


def test_malformed() -> None:
    """A statement that is not ASSERT NOT EXISTS is refused."""
    for script in ("SELECT 1;", "ASSERT NOT EXISTS (SELECT 1);"):
        with pytest.raises(errors.Invalid):
            assertions.parse(script)
    assert not assertions.parse("-- only a comment\n")


def test_named() -> None:
    """A violation naming lines marks only the validated facts named."""
    facts = [make("owners"), make("pat"), make("pbt", status="review")]
    row = {
        "entity": "acme",
        "basis": "consolidated",
        "line": "owners",
        "period": {
            "start": QUARTER.start,
            "end": QUARTER.end,
            "span": "Q",
        },
    }
    client = fakes.Violations({"line = 'owners'": [row]})
    script = fakes.kind().checks
    marked = assertions.Assertions(client, script).check("sha", facts)
    reason = next(
        found.reason
        for found in assertions.parse(script)
        if found.reason.startswith("V3")
    )
    assert marked == {facts[0]: (reason,)}
    assert all(found == {"document": "sha"} for found in client.parameters)
    other = dict(row)
    other["period"] = {"start": "2024-10-01", "end": "2024-12-31"}
    client = fakes.Violations({"line = 'owners'": [other]})
    assert not assertions.Assertions(client, script).check("sha", facts)


def test_unnamed() -> None:
    """A violation naming nothing marks every validated fact."""
    facts = [make("owners"), make("pat"), make("pbt", status="review")]
    client = fakes.Violations({"line = 'tax'": [{"f0_": 1}]})
    marked = assertions.Assertions(client, fakes.kind().checks).check(
        "sha", facts
    )
    assert set(marked) == {facts[0], facts[1]}
    assert all(
        reasons[0].startswith("V2") and len(reasons) == 1
        for reasons in marked.values()
    )


def test_holds() -> None:
    """Every assertion holding marks nothing."""
    facts = [make("owners")]
    client = fakes.Violations({})
    subject = assertions.Assertions(client, fakes.kind().checks)
    assert not subject.check("sha", facts)
    assert len(client.statements) == 4
