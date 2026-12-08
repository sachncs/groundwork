# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Assertions: a pack's checks.sql run against the loaded ledger.

The checks prove each fact in memory before it is loaded. A pack's
checks.sql restates the same rules as BigQuery ASSERT statements over
the facts one document loaded, so the ledger itself is proved too.
Each statement has the form

    ASSERT NOT EXISTS (<query>) AS '<name>: <message>'

and the query is run on its own, with @document set to the document's
digest, so every row it returns is a violation instead of a failed
script. A row that carries entity, basis, line or period columns
marks the validated facts it names; a row that names nothing marks
every validated fact of the document, so a broken rule never leaves
a fact loaded as good. The reason given is the assertion's message.

Example:
    >>> script = "ASSERT NOT EXISTS (SELECT 1) AS 'V9: broken';"
    >>> [(found.reason, found.query) for found in parse(script)]
    [('V9: broken', 'SELECT 1')]
"""

import dataclasses
import datetime
import re
from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import ledger

# Pylint reads the Client seam's stub body and wrongly infers that
# query returns nothing.
# pylint: disable=assignment-from-no-return

COMMENT = re.compile(r"--[^\n]*")
HEAD = re.compile(r"^ASSERT\s+NOT\s+EXISTS\s*\(", re.IGNORECASE)
TAIL = re.compile(r"\)\s*AS\s*'(?P<reason>[^']*)'$", re.IGNORECASE)
KEYS = ("entity", "basis", "line")
PERIOD = ("start", "end", "span")


@dataclasses.dataclass(frozen=True, slots=True)
class Assertion:
    """One ASSERT NOT EXISTS statement of a pack's checks.sql.

    Attributes:
        reason: The assertion's message, such as "V2: pbt less tax
            differs from pat"; its first word names the check.
        query: The query whose rows are violations.
    """

    reason: str
    query: str


def parse(script: str) -> tuple[Assertion, ...]:
    """Reads the assertions of a checks.sql script.

    Args:
        script: The script's text, comments included.

    Returns:
        The assertions, in script order.

    Raises:
        groundwork.core.errors.Invalid: A statement is not an
            "ASSERT NOT EXISTS (...) AS '...'" statement.
    """
    found: list[Assertion] = []
    for statement in COMMENT.sub("", script).split(";"):
        text = statement.strip()
        if not text:
            continue
        head, tail = HEAD.match(text), TAIL.search(text)
        if head is None or tail is None:
            raise errors.Invalid(
                "checks.sql: every statement must be"
                f" ASSERT NOT EXISTS (...) AS '...': {text[:60]!r}"
            )
        query = text[head.end() : tail.start()].strip()
        found.append(Assertion(tail.group("reason"), query))
    return tuple(found)


def cell(node: object) -> str:
    """Spells a result cell the way a fact's field is compared.

    Args:
        node: A cell value: text, a date or anything else.

    Returns:
        ISO text for a date, otherwise the value's text.
    """
    if isinstance(node, datetime.date):
        return node.isoformat()
    return str(node)


def fields(row: Mapping[str, object]) -> dict[str, str]:
    """Picks the columns of a violation that name facts.

    The period may come as one nested "period" column or as "start",
    "end" and "span" columns.

    Args:
        row: The violation, as returned by the client.

    Returns:
        Each naming column present, spelled for comparison.
    """
    found = {name: cell(row[name]) for name in KEYS if name in row}
    period = row.get("period")
    nested = period if isinstance(period, Mapping) else row
    for name in PERIOD:
        if name in nested:
            found[name] = cell(nested[name])
    return found


def spell(fact: values.Fact) -> dict[str, str]:
    """Spells the naming fields of a fact for comparison.

    Args:
        fact: The fact.

    Returns:
        Its entity, basis, line and period fields as text.
    """
    return {
        "entity": fact.entity,
        "basis": fact.basis,
        "line": fact.line,
        "start": fact.period.start.isoformat(),
        "end": fact.period.end.isoformat(),
        "span": fact.period.span,
    }


@dataclasses.dataclass(frozen=True)
class Assertions:
    """Runs a pack's checks.sql against one document's ledger facts.

    Attributes:
        client: Runs statements against the ledger.
        script: The pack's checks.sql text.
    """

    client: ledger.Client
    script: str

    def check(
        self, document: str, facts: Sequence[values.Fact]
    ) -> dict[values.Fact, tuple[str, ...]]:
        """Runs every assertion and names the facts each one breaks.

        Only validated facts can be marked, since the assertions read
        only validated rows; held facts keep their own reasons.

        Side effects: runs one read-only query per assertion through
        the client.

        Args:
            document: The digest of the document whose facts loaded.
            facts: The facts that document loaded.

        Returns:
            Each marked fact with the reasons of the assertions that
            returned a row naming it; empty when every assertion holds.

        Raises:
            groundwork.core.errors.Invalid: The script is malformed.
        """
        found: dict[values.Fact, list[str]] = {}
        candidates = [fact for fact in facts if fact.status == "validated"]
        for assertion in parse(self.script):
            rows = self.client.query(assertion.query, {"document": document})
            for row in rows:
                named = fields(row)
                for fact in candidates:
                    spelled = spell(fact)
                    if all(spelled[name] == named[name] for name in named):
                        reasons = found.setdefault(fact, [])
                        if assertion.reason not in reasons:
                            reasons.append(assertion.reason)
        return {fact: tuple(reasons) for fact, reasons in found.items()}
