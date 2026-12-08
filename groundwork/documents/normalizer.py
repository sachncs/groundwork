# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The normalizer: turns printed figures into ledger facts.

An extractor returns values exactly as printed. The normalizer parses
the printed text (commas, parentheses as negatives, dashes as zero),
applies the scale named by the unit header, maps the printed label to
a canonical line and taxonomy element, and reads the period from the
column heading. Every rule comes from a pack's normalize.yaml; this
module holds none of its own.

Example:
    >>> signs = {"parentheses": "negative", "dashes": "zero"}
    >>> parse("(1,234.50)", signs)
    Decimal('-1234.50')
    >>> canonical("V. Profit / (Loss) before tax")
    'profit before tax'
"""

import calendar
import dataclasses
import datetime
import decimal
import re
from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values
from groundwork.documents import locator

MONTHS = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
NUMERIC = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})\b")
WORDY = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?[\s-]+([a-z]{3,9})\.?[,\s-]+(\d{4})\b"
)
MONTHLY = re.compile(
    r"\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b"
)
DASHES = frozenset("-–—−")
NUMBER = re.compile(r"^\d+(\.\d+)?$")
PARENTHESES = re.compile(r"\([^)]*\)")
LETTERS = re.compile(r"[^a-z]+")
NUMERAL = re.compile(r"^([ivxlc]+|[a-z])$")
DAY = datetime.timedelta(days=1)


def section(rules: Mapping[str, object], key: str) -> Mapping[str, object]:
    """Reads one mapping from a pack's rules.

    Args:
        rules: The rules, or a part of them.
        key: The key that holds the mapping.

    Returns:
        The mapping, empty when the key is absent.

    Raises:
        groundwork.core.errors.Invalid: The key holds a non-mapping.
    """
    node = rules.get(key, {})
    if not isinstance(node, dict):
        raise errors.Invalid(f"normalize: {key} must be a mapping")
    return node


def strings(node: object, where: str) -> tuple[str, ...]:
    """Checks that a rule value is a list of text.

    Args:
        node: The rule value.
        where: The rule's name, for messages.

    Returns:
        The text values, in order.

    Raises:
        groundwork.core.errors.Invalid: The value is not a list of
            text.
    """
    if not isinstance(node, list) or not all(
        isinstance(entry, str) for entry in node
    ):
        raise errors.Invalid(f"normalize: {where} must be a list of text")
    return tuple(node)


def units(rules: Mapping[str, object]) -> dict[str, decimal.Decimal]:
    """Reads the scale of each unit name.

    Args:
        rules: The normalize rules.

    Returns:
        The factor of each unit name; "units" is always one.

    Raises:
        groundwork.core.errors.Invalid: A factor is not a number.
    """
    found = {"units": decimal.Decimal(1)}
    for name, factor in section(rules, "units").items():
        if isinstance(factor, bool) or not isinstance(factor, (int, float)):
            raise errors.Invalid(f"normalize: unit {name} needs a number")
        found[name] = decimal.Decimal(str(factor))
    return found


def parse(text: str, signs: Mapping[str, object]) -> decimal.Decimal:
    """Parses a value exactly as printed.

    Commas and spaces are dropped. A leading minus is negative; so are
    parentheses when the signs rule says "parentheses: negative". A
    lone dash is zero when the rule says "dashes: zero".

    Args:
        text: The printed value, such as "(1,234.50)".
        signs: The pack's sign rules.

    Returns:
        The value, before scaling.

    Raises:
        groundwork.core.errors.Invalid: The text is not a number.
    """
    raw = "".join(text.split()).replace(",", "")
    if signs.get("dashes") == "zero" and raw and set(raw) <= DASHES:
        return decimal.Decimal(0)
    negative = False
    if (
        signs.get("parentheses") == "negative"
        and raw.startswith("(")
        and raw.endswith(")")
    ):
        negative, raw = True, raw[1:-1]
    if raw[:1] in DASHES and len(raw) > 1:
        negative, raw = True, raw[1:]
    if not NUMBER.match(raw):
        raise errors.Invalid(f"normalize: {text!r} is not a number")
    value = decimal.Decimal(raw)
    return -value if negative else value


def canonical(label: str) -> str:
    """Reduces a printed label to the words that identify its line.

    Parenthesized asides, numbering, punctuation and case are dropped,
    so "V. Profit / (Loss) before tax" becomes "profit before tax".

    Args:
        label: The label as printed, or as a pack lists it.

    Returns:
        The label's identifying words, separated by single spaces.
    """
    words = LETTERS.sub(" ", PARENTHESES.sub(" ", label.lower())).split()
    while words and NUMERAL.match(words[0]):
        words.pop(0)
    return " ".join(words)


def calendarday(year: int, month: int, number: int) -> datetime.date | None:
    """Builds a date, or nothing when the parts are not a real day.

    Args:
        year: The year; two digits mean the 2000s.
        month: The month, one to twelve.
        number: The day of the month.

    Returns:
        The date, or None when it does not exist.
    """
    try:
        return datetime.date(
            year + 2000 if year < 100 else year, month, number
        )
    except ValueError:
        return None


def ordinal(word: str) -> int:
    """Reads a month name.

    Args:
        word: A month name or abbreviation, in lower case.

    Returns:
        The month number, or zero when the word is not a month.
    """
    prefix = word[:3]
    return MONTHS.index(prefix) + 1 if prefix in MONTHS else 0


def date(text: str, dayfirst: bool) -> datetime.date | None:
    """Finds the first date written in a heading.

    Args:
        text: The heading, in lower case.
        dayfirst: True when numeric dates put the day first.

    Returns:
        The earliest date in the text, or None when there is none.
    """
    found: list[tuple[int, datetime.date | None]] = []
    for match in NUMERIC.finditer(text):
        first, second, year = (int(group) for group in match.groups())
        number, index = (first, second) if dayfirst else (second, first)
        found.append((match.start(), calendarday(year, index, number)))
    for match in WORDY.finditer(text):
        found.append(
            (
                match.start(),
                calendarday(
                    int(match.group(3)),
                    ordinal(match.group(2)),
                    int(match.group(1)),
                ),
            )
        )
    for match in MONTHLY.finditer(text):
        found.append(
            (
                match.start(),
                calendarday(
                    int(match.group(3)),
                    ordinal(match.group(1)),
                    int(match.group(2)),
                ),
            )
        )
    dates = sorted((start, day) for start, day in found if day is not None)
    return dates[0][1] if dates else None


def shift(day: datetime.date, months: int) -> datetime.date:
    """Moves a date back by whole months, keeping the day if it can.

    Args:
        day: The date to move.
        months: How many months to move back.

    Returns:
        The earlier date.
    """
    year, index = divmod(day.year * 12 + day.month - 1 - months, 12)
    last = calendar.monthrange(year, index + 1)[1]
    return datetime.date(year, index + 1, min(day.day, last))


@dataclasses.dataclass(frozen=True)
class Normalizer:
    """Converts printed figures to facts using a pack's rules.

    Attributes:
        rules: The pack's normalize rules: "units", "aliases",
            "signs", "periods", "lines" and "taxonomy".
        taxonomy: The taxonomy whose elements facts carry, such as
            "indas"; empty means the rules' own "taxonomy".
    """

    rules: Mapping[str, object]
    taxonomy: str = ""

    def facts(
        self,
        figures: Sequence[values.Figure],
        entity: str,
        basis: str,
        currency: str,
    ) -> tuple[values.Fact, ...]:
        """Normalizes the figures whose labels map to a known line.

        Figures with labels the rules do not map are dropped.

        Args:
            figures: The figures an extractor returned.
            entity: The reporting entity's identifier.
            basis: "standalone" or "consolidated".
            currency: The ISO currency code of the statement.

        Returns:
            One fact per mapped figure, in figure order.

        Raises:
            groundwork.core.errors.Invalid: A mapped figure's value or
                heading cannot be read, or the rules are malformed.
        """
        table = self.lines()
        signs = section(self.rules, "signs")
        found: list[values.Fact] = []
        for figure in figures:
            match = table.get(canonical(figure.label))
            if match is None:
                continue
            line, element = match
            scale, factor = self.scale(figure.unit)
            found.append(
                values.Fact(
                    entity=entity,
                    basis=basis,
                    period=self.period(figure.heading),
                    line=line,
                    value=parse(figure.text, signs) * factor,
                    currency=currency,
                    element=element,
                    label=figure.label,
                    scale=scale,
                    page=figure.page,
                    text=figure.text,
                )
            )
        return tuple(found)

    def lines(self) -> dict[str, tuple[str, str]]:
        """Maps each known label to its canonical line and element.

        Returns:
            The line and taxonomy element of each canonical label.

        Raises:
            groundwork.core.errors.Invalid: A line is malformed or two
                lines claim the same label.
        """
        taxonomy = self.taxonomy or str(self.rules.get("taxonomy", ""))
        table: dict[str, tuple[str, str]] = {}
        for line, node in section(self.rules, "lines").items():
            if not isinstance(node, dict):
                raise errors.Invalid(f"normalize: line {line} malformed")
            element = section(node, "elements").get(taxonomy, "")
            for label in strings(node.get("labels"), f"{line}.labels"):
                key = canonical(label)
                if table.get(key, (line,))[0] != line:
                    raise errors.Invalid(f"normalize: {label!r} is ambiguous")
                table[key] = (line, str(element or ""))
        return table

    def scale(self, unit: str) -> tuple[str, decimal.Decimal]:
        """Reads the scale a unit header names.

        Args:
            unit: The unit header as printed, such as "(₹ in lakhs)".

        Returns:
            The unit name and its factor. When the header names no
            known unit, the header itself and a factor of one: the
            value stays unscaled, and the checks hold the fact for
            review as an unknown unit.

        Raises:
            groundwork.core.errors.Invalid: The rules are malformed.
        """
        factors = units(self.rules)
        aliases = section(self.rules, "aliases")
        for token in LETTERS.sub(" ", unit.lower()).split():
            for name in (token, token + "s", aliases.get(token)):
                if isinstance(name, str) and name in factors:
                    return name, factors[name]
        return unit.strip(), decimal.Decimal(1)

    def period(self, heading: str) -> values.Period:
        """Reads the period a column heading names.

        Args:
            heading: The heading as printed, such as "Quarter ended
                31.03.2026".

        Returns:
            The period, marked derived when the rules say so.

        Raises:
            groundwork.core.errors.Invalid: The heading names no date
                or no span, or the rules are malformed.
        """
        rules = section(self.rules, "periods")
        text = locator.flatten(heading)
        end = date(text, rules.get("dayfirst", True) is True)
        if end is None:
            raise errors.Invalid(f"normalize: no date in {heading!r}")
        span, months = self.span(rules, text)
        derived = section(rules, "derived")
        balancing = span == derived.get("span") and (
            end.month == derived.get("month")
            or any(
                cue in text for cue in strings(derived.get("cues", []), "cues")
            )
        )
        return values.Period(
            start=shift(end + DAY, months),
            end=end,
            span=span,
            derived=balancing,
        )

    def span(self, rules: Mapping[str, object], text: str) -> tuple[str, int]:
        """Finds the span a heading names, first matching rule first.

        Args:
            rules: The period rules.
            text: The flattened heading.

        Returns:
            The span, such as "Q", and its length in months.

        Raises:
            groundwork.core.errors.Invalid: No span rule matches, or a
                rule is malformed.
        """
        spans = rules.get("spans")
        if not isinstance(spans, list):
            raise errors.Invalid("normalize: periods.spans must be a list")
        for entry in spans:
            if not isinstance(entry, dict):
                raise errors.Invalid("normalize: a span rule is malformed")
            span, months = entry.get("span"), entry.get("months")
            if not isinstance(span, str) or not isinstance(months, int):
                raise errors.Invalid(f"normalize: span {span!r} malformed")
            if any(cue in text for cue in strings(entry.get("cues"), span)):
                return span, months
        raise errors.Invalid(f"normalize: no span in {text!r}")
