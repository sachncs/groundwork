# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The checks: every fact proved before it is trusted.

Each normalized fact is checked deterministically before it is loaded.
A fact that fails any check is held with status "review" and the
reasons why; it is never loaded as good. The checks are:

    V1  provenance: the printed text is on the cited page and parses
        to the value after scaling
    V2  pbt - tax = pat, within one unit of the reported scale
    V3  owners + minority = pat
    V4  pbt = profit before exceptional items + exceptional items
    V5  four quarters sum to the full year, unless one is derived
    V6  a value differs from an earlier filing's: a restatement
    V7  a value differs from the XBRL filing's

A fact whose unit header names no unit the pack knows is held too,
since its value could not be scaled, and so is a line printed twice
for one period with two values.

V2 to V4 are identities a pack's normalize.yaml declares, so the
same code checks any industry's arithmetic.

Example:
    >>> import datetime, decimal
    >>> period = values.Period(datetime.date(2025, 4, 1),
    ...                        datetime.date(2026, 3, 31), "FY")
    >>> fact = values.Fact(entity="acme", basis="standalone",
    ...                    period=period, line="pat",
    ...                    value=decimal.Decimal("120"), currency="INR",
    ...                    page=1, text="120")
    >>> rules = {"signs": {"parentheses": "negative"}}
    >>> outcome, = Checks(rules).run([fact], {1: "Profit 120"})
    >>> outcome.fact.status, outcome.reasons
    ('validated', ())
"""

import dataclasses
import decimal
import itertools
import re
from collections.abc import Iterator, Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import locator
from groundwork.documents import normalizer

BEFORE = r"(?<![\w.,(\-–—−])"
AFTER = r"(?![\w.,)])"
YEAR = "FY"
QUARTER = "Q"


@dataclasses.dataclass(frozen=True, slots=True)
class Outcome:
    """The checks' ruling on one fact.

    Attributes:
        fact: The fact, with status and restated set by the checks.
        reasons: Why the fact is held; empty when it is validated.
    """

    fact: values.Fact
    reasons: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Identity:
    """An arithmetic identity between lines of one period.

    Attributes:
        name: The check's name, such as "V2".
        total: The line the parts must add up to.
        parts: The lines that must be present, with their signs.
        optional: Lines added with their signs only when present.
    """

    name: str
    total: str
    parts: Mapping[str, int]
    optional: Mapping[str, int]


def key(fact: values.Fact) -> tuple[object, ...]:
    """Names the line, entity, basis and period a fact reports.

    The derived flag is ignored, so a balancing figure matches the
    same period reported directly.

    Args:
        fact: The fact.

    Returns:
        A hashable key for matching facts across filings.
    """
    period = fact.period
    return (
        fact.entity,
        fact.basis,
        fact.line,
        period.start,
        period.end,
        period.span,
    )


def signs(node: object, where: str) -> Mapping[str, int]:
    """Reads a mapping of lines to signs from an identity rule.

    Args:
        node: The rule value.
        where: The rule's name, for messages.

    Returns:
        Each line and its sign, plus or minus one.

    Raises:
        groundwork.core.errors.Invalid: The value is malformed.
    """
    if not isinstance(node, dict) or not all(
        isinstance(line, str) and sign in (1, -1)
        for line, sign in node.items()
    ):
        raise errors.Invalid(f"identity {where}: lines need signs 1 or -1")
    return node


def identities(rules: Mapping[str, object]) -> tuple[Identity, ...]:
    """Reads the identity rules a pack declares.

    Args:
        rules: The pack's normalize rules.

    Returns:
        The identities, in declared order.

    Raises:
        groundwork.core.errors.Invalid: A rule is malformed.
    """
    node = rules.get("identities", [])
    if not isinstance(node, list):
        raise errors.Invalid("identities must be a list")
    found: list[Identity] = []
    for entry in node:
        if not isinstance(entry, dict):
            raise errors.Invalid("an identity is malformed")
        name, total = entry.get("name"), entry.get("total")
        if not isinstance(name, str) or not isinstance(total, str):
            raise errors.Invalid("an identity needs a name and a total")
        found.append(
            Identity(
                name=name,
                total=total,
                parts=signs(entry.get("parts"), name),
                optional=signs(entry.get("optional", {}), name),
            )
        )
    return tuple(found)


def printed(text: str, page: str) -> bool:
    """Reports whether a value is printed on a page as it was read.

    The value must stand alone: "1,234" does not match inside
    "21,234" or "(1,234)", so a dropped digit or sign is caught.

    Args:
        text: The value as the extractor read it.
        page: The page's text layer.

    Returns:
        True when the text appears on the page as a whole value.
    """
    pattern = BEFORE + re.escape(locator.flatten(text)) + AFTER
    return re.search(pattern, locator.flatten(page)) is not None


@dataclasses.dataclass(frozen=True)
class Checks:
    """Applies checks V1 to V7 to the facts of one document.

    Attributes:
        rules: The pack's normalize rules: "units" and "signs" for
            provenance and tolerances, "identities" for V2 to V4.
    """

    rules: Mapping[str, object]

    def run(
        self,
        facts: Sequence[values.Fact],
        pages: Mapping[int, str],
        earlier: Sequence[values.Fact] = (),
        xbrl: Sequence[values.Fact] = (),
    ) -> tuple[Outcome, ...]:
        """Checks every fact and rules on each.

        Args:
            facts: The normalized facts of one document.
            pages: The text layer of each cited page, by page number.
            earlier: Facts already in the ledger, for V6.
            xbrl: Facts from XBRL filings, for V7.

        Returns:
            One outcome per fact, in order. A fact with any reason has
            status "review"; a restated one has restated set.

        Raises:
            groundwork.core.errors.Invalid: The rules are malformed.
        """
        found: dict[int, list[str]] = {
            index: [] for index in range(len(facts))
        }
        for index, reason in itertools.chain(
            self.units(facts),
            self.provenance(facts, pages),
            self.duplicates(facts),
            self.identities(facts),
            self.quarters(facts),
            self.restatements(facts, earlier),
            self.filings(facts, xbrl),
        ):
            found[index].append(reason)
        outcomes: list[Outcome] = []
        for index, fact in enumerate(facts):
            reasons = tuple(found[index])
            outcomes.append(
                Outcome(
                    dataclasses.replace(
                        fact,
                        status="review" if reasons else "validated",
                        restated=fact.restated
                        or any(reason.startswith("V6") for reason in reasons),
                    ),
                    reasons,
                )
            )
        return tuple(outcomes)

    def tolerance(self, facts: Sequence[values.Fact]) -> decimal.Decimal:
        """Gives one unit of the coarsest scale among some facts.

        Args:
            facts: The facts being compared.

        Returns:
            The largest unit factor among their scales.

        Raises:
            groundwork.core.errors.Invalid: The units are malformed.
        """
        factors = normalizer.units(self.rules)
        return max(
            (factors.get(fact.scale, decimal.Decimal(1)) for fact in facts),
            default=decimal.Decimal(1),
        )

    def units(self, facts: Sequence[values.Fact]) -> Iterator[tuple[int, str]]:
        """Flags facts whose unit header names no unit the pack knows.

        Such a fact's value was left unscaled, so it must never be
        loaded as validated.

        Args:
            facts: The facts.

        Yields:
            The index of each such fact and the reason.

        Raises:
            groundwork.core.errors.Invalid: The units are malformed.
        """
        known = normalizer.units(self.rules)
        for index, fact in enumerate(facts):
            if fact.scale not in known:
                yield index, f"unknown unit: {fact.scale}"

    def provenance(
        self, facts: Sequence[values.Fact], pages: Mapping[int, str]
    ) -> Iterator[tuple[int, str]]:
        """V1: each value is on its cited page and parses to itself.

        Facts that cite no page and no text, such as XBRL facts, are
        not checked.

        Args:
            facts: The facts.
            pages: The text layer of each cited page.

        Yields:
            The index of each failing fact and the reason.

        Raises:
            groundwork.core.errors.Invalid: The rules are malformed.
        """
        rules = normalizer.section(self.rules, "signs")
        for index, fact in enumerate(facts):
            if fact.page is None and fact.text is None:
                continue
            page = pages.get(fact.page) if fact.page is not None else None
            if fact.text is None or page is None:
                yield index, f"V1: page {fact.page} text is not available"
                continue
            if not printed(fact.text, page):
                yield index, f"V1: {fact.text!r} is not on page {fact.page}"
                continue
            try:
                value = normalizer.parse(fact.text, rules)
            except errors.Invalid:
                yield index, f"V1: {fact.text!r} is not a number"
                continue
            factor = normalizer.units(self.rules).get(fact.scale)
            if factor is not None and value * factor != fact.value:
                yield index, f"V1: {fact.text!r} does not give {fact.value}"

    def duplicates(
        self, facts: Sequence[values.Fact]
    ) -> Iterator[tuple[int, str]]:
        """Flags a line printed twice for a period with two values.

        Args:
            facts: The facts.

        Yields:
            The index of each conflicting fact and the reason.
        """
        seen: dict[tuple[object, ...], set[decimal.Decimal]] = {}
        for fact in facts:
            seen.setdefault(key(fact), set()).add(fact.value)
        for index, fact in enumerate(facts):
            if len(seen[key(fact)]) > 1:
                yield index, f"conflict: {fact.line} has several values"

    def identities(
        self, facts: Sequence[values.Fact]
    ) -> Iterator[tuple[int, str]]:
        """V2 to V4: the pack's identities hold within each period.

        An identity is checked only for periods that report its total
        and every required part.

        Args:
            facts: The facts.

        Yields:
            The index of each fact in a broken identity and why.

        Raises:
            groundwork.core.errors.Invalid: The rules are malformed.
        """
        groups: dict[tuple[object, ...], dict[str, int]] = {}
        for index, fact in enumerate(facts):
            group = (fact.entity, fact.basis, fact.period)
            groups.setdefault(group, {}).setdefault(fact.line, index)
        for identity in identities(self.rules):
            for lines in groups.values():
                yield from self.identity(identity, lines, facts)

    def identity(
        self,
        identity: Identity,
        lines: Mapping[str, int],
        facts: Sequence[values.Fact],
    ) -> Iterator[tuple[int, str]]:
        """Checks one identity within one period.

        Args:
            identity: The identity.
            lines: The index of the fact for each line in the period.
            facts: The facts.

        Yields:
            The index of each involved fact and the reason, when the
            identity is broken.

        Raises:
            groundwork.core.errors.Invalid: The units are malformed.
        """
        if identity.total not in lines or not all(
            part in lines for part in identity.parts
        ):
            return
        terms = {**identity.optional, **identity.parts}
        present = {line: sign for line, sign in terms.items() if line in lines}
        involved = [lines[line] for line in [identity.total, *present]]
        computed = sum(
            (
                sign * facts[lines[line]].value
                for line, sign in present.items()
            ),
            decimal.Decimal(0),
        )
        difference = computed - facts[lines[identity.total]].value
        tolerance = self.tolerance([facts[index] for index in involved])
        if abs(difference) > tolerance:
            reason = (
                f"{identity.name}: {identity.total} differs from its parts"
                f" by {difference}"
            )
            for index in involved:
                yield index, reason

    def quarters(
        self, facts: Sequence[values.Fact]
    ) -> Iterator[tuple[int, str]]:
        """V5: four reported quarters sum to their full year.

        Skipped when fewer than four quarters are reported or when
        one of them is derived as the balancing figure.

        Args:
            facts: The facts.

        Yields:
            The index of the year and each quarter, and the reason,
            when they disagree.

        Raises:
            groundwork.core.errors.Invalid: The units are malformed.
        """
        for index, year in enumerate(facts):
            if year.period.span != YEAR:
                continue
            within: dict[values.Period, int] = {}
            for other, fact in enumerate(facts):
                if (
                    fact.period.span == QUARTER
                    and (fact.entity, fact.basis, fact.line)
                    == (year.entity, year.basis, year.line)
                    and fact.period.start >= year.period.start
                    and fact.period.end <= year.period.end
                ):
                    within.setdefault(fact.period, other)
            if len(within) != 4 or any(period.derived for period in within):
                continue
            involved = [index, *within.values()]
            total = sum(
                (facts[other].value for other in within.values()),
                decimal.Decimal(0),
            )
            tolerance = self.tolerance([facts[other] for other in involved])
            if abs(total - year.value) > tolerance:
                reason = f"V5: quarters sum to {total}, not {year.value}"
                for other in involved:
                    yield other, reason

    def restatements(
        self, facts: Sequence[values.Fact], earlier: Sequence[values.Fact]
    ) -> Iterator[tuple[int, str]]:
        """V6: detects values that differ from an earlier filing.

        A restated fact is held for review and marked restated; the
        earlier fact stays in the ledger, which is append-only.

        Args:
            facts: The facts.
            earlier: Facts already in the ledger.

        Yields:
            The index of each restated fact and the reason.

        Raises:
            groundwork.core.errors.Invalid: The units are malformed.
        """
        known = {key(fact): fact for fact in earlier}
        for index, fact in enumerate(facts):
            prior = known.get(key(fact))
            if prior is None or (
                prior.document is not None and prior.document == fact.document
            ):
                continue
            if abs(prior.value - fact.value) > self.tolerance([fact]):
                yield index, f"V6: restated from {prior.value} to {fact.value}"

    def filings(
        self, facts: Sequence[values.Fact], xbrl: Sequence[values.Fact]
    ) -> Iterator[tuple[int, str]]:
        """V7: each value equals the XBRL filing's, where one exists.

        A filed fact matches a fact of the same entity, basis, line,
        period and currency; a filing reported in another currency is
        never compared, since its value is not the same measure.

        Args:
            facts: The facts.
            xbrl: Facts from XBRL filings.

        Yields:
            The index of each disagreeing fact and the reason.

        Raises:
            groundwork.core.errors.Invalid: The units are malformed.
        """
        filed = {(*key(fact), fact.currency): fact.value for fact in xbrl}
        for index, fact in enumerate(facts):
            value = filed.get((*key(fact), fact.currency))
            if value is None:
                continue
            if abs(value - fact.value) > self.tolerance([fact]):
                yield index, f"V7: XBRL reports {value}, not {fact.value}"
