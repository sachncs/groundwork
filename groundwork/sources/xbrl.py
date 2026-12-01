# Copyright 2026 The Groundwork Authors. All rights reserved.
"""XBRL: filed financial facts, read in the SEC companyfacts shape.

The Xbrl source binds some reporting entities. A fetch callable
returns an entity's facts as JSON shaped like the SEC companyfacts
API: {"facts": {taxonomy: {element: {"units": {unit: [entry]}}}}},
where each entry has "val", "start", "end", "fy", "fp", "form",
"filed" and "accn". The constructor maps canonical lines (pbt, tax,
pat, owners, minority) to elements, and facts turns the entries of
those elements into ledger facts on a consolidated basis.

Typical use:

    >>> import datetime
    >>> from groundwork.sources import xbrl
    >>> xbrl.span(datetime.date(2025, 1, 1),
    ...           datetime.date(2025, 3, 31), "Q1")
    'Q'
"""

import datetime
import decimal
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from groundwork.core import errors
from groundwork.core import values
from groundwork.sources import fingerprints
from groundwork.sources import freshness

LINES = ("pbt", "tax", "pat", "owners", "minority")
SPANS = ((80, 100, "Q"), (170, 195, "H"), (260, 285, "9M"), (350, 380, "FY"))
PARTS = (("FY", "FY"), ("Q", "Q"), ("H", "H"))
COLUMNS = (
    "entity",
    "basis",
    "line",
    "start",
    "end",
    "span",
    "value",
    "currency",
    "element",
    "restated",
)

Document = Mapping[str, Any]


def span(start: datetime.date, end: datetime.date, part: str) -> str:
    """Names the span of a reporting period.

    The span follows from the period's length; the fiscal period
    reported with the fact decides only when the length is unusual.

    Args:
        start: The first day of the period.
        end: The last day of the period.
        part: The filing's fiscal period, such as "Q2" or "FY".

    Returns:
        "Q", "H", "9M" or "FY".

    Raises:
        errors.Invalid: Neither the length nor the fiscal period
            names a span.
    """
    days = (end - start).days + 1
    for low, high, name in SPANS:
        if low <= days <= high:
            return name
    for mark, name in PARTS:
        if part.startswith(mark):
            return name
    raise errors.Invalid(f"no span for {start} to {end} ({part})")


def element(text: str) -> tuple[str, str]:
    """Splits a qualified element name.

    Args:
        text: An element such as "us-gaap:ProfitLoss".

    Returns:
        The taxonomy and the element name.

    Raises:
        errors.Invalid: The element has no taxonomy prefix.
    """
    taxonomy, _, name = text.partition(":")
    if not taxonomy or not name:
        raise errors.Invalid(f"{text!r} is not taxonomy:Element")
    return taxonomy, name


def order(entry: Mapping[str, Any]) -> tuple[str, int]:
    """Ranks entries for one period from earliest to latest filing.

    Args:
        entry: A companyfacts entry.

    Returns:
        The filing date, then the fiscal year, for sorting.
    """
    return str(entry.get("filed", "")), int(entry.get("fy") or 0)


class Xbrl:
    """An XBRL source bound to some reporting entities.

    Attributes:
        name: The configured source name.
        fetch: Returns an entity's facts in the companyfacts shape.
        entities: The bound entity identifiers, such as CIKs.
        elements: The element each canonical line maps to.
    """

    def __init__(
        self,
        name: str,
        fetch: Callable[[str], Document],
        entities: Sequence[str],
        elements: Mapping[str, str],
    ) -> None:
        """Binds the source to its entities and line mapping.

        Args:
            name: The configured source name.
            fetch: Returns an entity's facts in the companyfacts shape.
            entities: The entity identifiers to bind.
            elements: Maps lines in LINES to qualified elements,
                such as {"pat": "us-gaap:ProfitLoss"}.

        Raises:
            errors.Invalid: A line is not canonical or an element has
                no taxonomy prefix.
        """
        for line, text in elements.items():
            if line not in LINES:
                raise errors.Invalid(f"{line!r} is not a canonical line")
            element(text)
        self.name = name
        self.fetch = fetch
        self.entities = tuple(sorted(entities))
        self.elements = dict(sorted(elements.items()))

    def entries(
        self, document: Document, line: str
    ) -> list[tuple[str, dict[str, Any]]]:
        """Lists the filed entries of the element a line maps to.

        Args:
            document: An entity's facts.
            line: A mapped canonical line.

        Returns:
            Pairs of unit and entry, in unit order then filing order.
        """
        taxonomy, name = element(self.elements[line])
        facts = document.get("facts", {}).get(taxonomy, {}).get(name, {})
        units = facts.get("units", {})
        return [
            (unit, entry) for unit in sorted(units) for entry in units[unit]
        ]

    def survey(self) -> list[values.Asset]:
        """Lists each bound entity with the lines it reports.

        Returns:
            One asset of kind "document" per entity, ordered by
            entity, with one column per line that has filed facts.
        """
        assets = []
        for entity in self.entities:
            document = self.fetch(entity)
            columns = tuple(
                values.Column(
                    name=line, kind="NUMERIC", description=self.elements[line]
                )
                for line in self.elements
                if self.entries(document, line)
            )
            assets.append(
                values.Asset(
                    source=self.name,
                    name=entity,
                    kind="document",
                    columns=columns,
                    description=str(document.get("entityName", "")),
                )
            )
        return assets

    def facts(self, entity: str) -> tuple[values.Fact, ...]:
        """Reads an entity's mapped facts on a consolidated basis.

        Entries without a start date are instants and are skipped.
        When several filings report the same period, the latest
        filing wins and the fact is restated if any value differs.

        Args:
            entity: A bound entity identifier.

        Returns:
            The facts, ordered by line, unit and period.

        Raises:
            errors.Invalid: An entry's period names no span.
        """
        document = self.fetch(entity)
        found = []
        for line in self.elements:
            periods: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
            for unit, entry in self.entries(document, line):
                if entry.get("start") and entry.get("end"):
                    key = (unit, str(entry["start"]), str(entry["end"]))
                    periods.setdefault(key, []).append(entry)
            for (unit, start, end), filed in sorted(periods.items()):
                latest = max(filed, key=order)
                first = datetime.date.fromisoformat(start)
                last = datetime.date.fromisoformat(end)
                found.append(
                    values.Fact(
                        entity=entity,
                        basis="consolidated",
                        period=values.Period(
                            start=first,
                            end=last,
                            span=span(first, last, str(latest.get("fp", ""))),
                        ),
                        line=line,
                        value=decimal.Decimal(str(latest["val"])),
                        currency=unit,
                        element=self.elements[line],
                        label=element(self.elements[line])[1],
                        restated=len({str(entry["val"]) for entry in filed})
                        > 1,
                    )
                )
        return tuple(found)

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Hashes the asset's identity, structure and meaning.

        Args:
            asset: An asset returned by survey.

        Returns:
            The asset's fingerprint.
        """
        return fingerprints.fingerprint(asset)

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Counts an entity's mapped facts and finds its last filing.

        Args:
            asset: The entity to profile.
            claims: The claims to re-check; only freshness applies.

        Returns:
            The number of facts, the latest filing date and the
            broken claims.

        Raises:
            errors.Invalid: A claim is not about freshness.
        """
        document = self.fetch(asset.name)
        dates = [
            datetime.datetime.fromisoformat(str(entry["filed"])).replace(
                tzinfo=datetime.timezone.utc
            )
            for line in self.elements
            for _, entry in self.entries(document, line)
            if entry.get("filed")
        ]
        newest = max(dates, default=None)
        now = datetime.datetime.now(datetime.timezone.utc)
        broken = []
        for claim in claims:
            if claim.kind != "freshness":
                raise errors.Invalid(f"an entity cannot hold {claim.kind!r}")
            if freshness.stale(claim, newest, now):
                broken.append(claim)
        return values.Profile(
            rows=len(self.facts(asset.name)),
            modified=newest,
            broken=tuple(broken),
        )

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Reports whether the caller may read an entity's facts.

        XBRL filings are public, so every bound entity is readable.

        Args:
            asset: The entity in question.
            credentials: The caller's credentials; unused.

        Returns:
            True when the entity is bound to this source.
        """
        del credentials  # Unused: public filings need no grant.
        return asset.name in self.entities

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Answers "facts <entity>" with the entity's mapped facts.

        Args:
            statement: "facts" followed by a bound entity identifier.
            credentials: The caller's credentials; unused.
            limits: The caps the call must obey.

        Returns:
            The receipt, one row per fact, at most limits.rows rows.

        Raises:
            errors.Breach: The statement is not "facts <entity>" for a
                bound entity.
        """
        del credentials  # Unused: public filings need no grant.
        words = statement.split()
        if len(words) != 2 or words[0] != "facts":
            raise errors.Breach("expected 'facts <entity>'")
        if words[1] not in self.entities:
            raise errors.Breach(f"{words[1]} is not a bound entity")
        rows = tuple(
            (
                fact.entity,
                fact.basis,
                fact.line,
                fact.period.start.isoformat(),
                fact.period.end.isoformat(),
                fact.period.span,
                fact.value,
                fact.currency,
                fact.element,
                fact.restated,
            )
            for fact in self.facts(words[1])
        )
        return values.Receipt(
            source=self.name,
            statement=statement,
            columns=COLUMNS,
            rows=rows[: limits.rows],
        )
