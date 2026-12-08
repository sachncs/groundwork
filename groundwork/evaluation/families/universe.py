# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The synthetic finance universe: ground truth by construction.

Question families need answers no model decides. This module expands a
small specification into groups of filers and their checked financial
facts, so the gold for every question is known because the data was
generated. The same seed always gives the same universe.

Every amount is a decimal.Decimal in base currency units and a whole
multiple of the currency's grain, one hundredth of its largest
reporting unit, so every printed figure is exact to two places and the
identities hold exactly:

* pbt - tax + discontinued = pat, where discontinued operations exist
  only as a planted trap and are otherwise absent (zero);
* owners + minority = pat;
* Q1 + Q2 + Q3 + Q4 = FY, with Q4 marked derived for listed filers;
* a parent's consolidated figures are its own standalone figures plus
  its subsidiaries' and its share of its associates' profit.

Example:
    >>> from groundwork.evaluation.families import universe
    >>> world = universe.Universe(groups=2, decoys=10)
    >>> ledger = world.generate()
    >>> len(ledger.traps.losses)
    8
    >>> ledger.entities[0].role
    'parent'
    >>> len(list(world.haystack()))
    10
"""

import calendar
import dataclasses
import datetime
import decimal
import hashlib
import pathlib
import random
import re
import types
from collections.abc import Iterator, Mapping, Sequence

import yaml

from groundwork.core import errors
from groundwork.core import values

STEMS = (
    "Acme",
    "Borealis",
    "Cedar",
    "Delta",
    "Everest",
    "Falcon",
    "Granite",
    "Harbor",
    "Indigo",
    "Juniper",
    "Kestrel",
    "Lotus",
    "Meridian",
    "Nimbus",
    "Orion",
    "Pinnacle",
    "Quartz",
    "Redwood",
    "Summit",
    "Trident",
)
SECTORS = (
    "Power",
    "Retail",
    "Logistics",
    "Finance",
    "Steel",
    "Cement",
    "Textiles",
    "Pharma",
    "Foods",
    "Chemicals",
    "Realty",
    "Telecom",
    "Motors",
    "Software",
    "Energy",
)
SYLLABLES = (
    "ka",
    "lo",
    "mi",
    "ra",
    "ven",
    "tor",
    "sul",
    "bri",
    "dex",
    "nor",
    "pal",
    "qua",
    "zim",
    "fer",
    "gal",
    "hox",
    "jun",
    "wil",
    "yar",
    "cos",
)
SUFFIXES = ("Ltd", "Limited", "Pvt Ltd", "LLP", "Corp")
QUARTERS = ("Q1", "Q2", "Q3", "Q4")
PERIODS = (*QUARTERS, "FY")
BASES = ("standalone", "consolidated")
LINES = (
    "revenue",
    "exceptional",
    "associates",
    "pbt",
    "tax",
    "pat",
    "owners",
    "minority",
)
SCALES = types.MappingProxyType(
    {
        "units": decimal.Decimal(1),
        "thousands": decimal.Decimal(10**3),
        "lakhs": decimal.Decimal(10**5),
        "millions": decimal.Decimal(10**6),
        "crores": decimal.Decimal(10**7),
    }
)
UNITS = types.MappingProxyType(
    {"inr": ("lakhs", "crores"), "usd": ("millions", "thousands")}
)
TRAPS = types.MappingProxyType(
    {
        "restatements": 2,
        "discontinued": 1,
        "losses": 8,
        "missing": 5,
        "restricted": 3,
        "lookalikes": 20,
    }
)
LABELS = types.MappingProxyType(
    {
        "revenue": "Revenue from operations",
        "exceptional": "Exceptional items",
        "associates": "Share of profit of associates and joint ventures",
        "pbt": "Profit before tax",
        "tax": "Tax expense",
        "pat": "Profit for the period",
        "owners": "Profit attributable to owners of the parent",
        "minority": "Profit attributable to non-controlling interests",
        "discontinued": "Profit from discontinued operations",
    }
)
ELEMENTS = types.MappingProxyType(
    {
        "revenue": "RevenueFromOperations",
        "exceptional": "ExceptionalItemsBeforeTax",
        "associates": (
            "ShareOfProfitLossOfAssociatesAndJointVentures"
            "AccountedForUsingEquityMethod"
        ),
        "pbt": "ProfitBeforeTax",
        "tax": "TaxExpense",
        "pat": "ProfitLossForPeriod",
        "owners": "ProfitLossAttributableToOwnersOfParent",
        "minority": "ProfitLossAttributableToNonControllingInterests",
        "discontinued": "ProfitLossFromDiscontinuedOperations",
    }
)
TAXONOMIES = types.MappingProxyType({"INR": "ind-as", "USD": "ifrs-full"})
# Quarterly revenue in base units. Filers outside the home currency are
# kept far smaller, so a ranking in the home currency holds at any
# exchange rate up to one hundred.
MAGNITUDES = types.MappingProxyType({"INR": (5e8, 5e10), "USD": (5e5, 5e6)})
YEAR = re.compile(r"^FY\d{4}$")


def slug(title: str) -> str:
    """Turns an entity title into its one-word identifier.

    Args:
        title: The entity's printed name, such as "Acme Power Ltd".

    Returns:
        The lowercase letters of the title, such as "acmepowerltd".
    """
    return "".join(letter for letter in title.lower() if letter.isalpha())


def quantize(
    amount: decimal.Decimal, grain: decimal.Decimal
) -> decimal.Decimal:
    """Rounds an amount to a whole number of grains.

    Args:
        amount: The amount in base units.
        grain: The smallest amount the currency is reported to.

    Returns:
        The nearest multiple of the grain, rounding half to even.
    """
    count = (amount / grain).to_integral_value(decimal.ROUND_HALF_EVEN)
    return count * grain


def printed(value: decimal.Decimal, scale: str) -> str:
    """Formats a value as a statement prints it in its scale.

    Args:
        value: The value in base units.
        scale: The reporting unit, such as "lakhs".

    Returns:
        The figure to two places with thousands separators, and in
        parentheses when negative, such as "(1,234.50)".
    """
    amount = value / SCALES[scale]
    text = f"{abs(amount):,.2f}"
    return f"({text})" if amount < 0 else text


def digest(text: str) -> str:
    """Names a synthetic filing by the SHA-256 of a description.

    Args:
        text: A description unique to the filing.

    Returns:
        The hexadecimal digest.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def shift(month: tuple[int, int], count: int) -> tuple[int, int]:
    """Moves a calendar month forwards or backwards.

    Args:
        month: The year and the month, from one to twelve.
        count: How many months to move; negative moves back.

    Returns:
        The year and month reached.
    """
    index = month[0] * 12 + month[1] - 1 + count
    return index // 12, index % 12 + 1


def first(month: tuple[int, int]) -> datetime.date:
    """Gives the first day of a month.

    Args:
        month: The year and the month.

    Returns:
        The date of the month's first day.
    """
    return datetime.date(month[0], month[1], 1)


def last(month: tuple[int, int]) -> datetime.date:
    """Gives the last day of a month.

    Args:
        month: The year and the month.

    Returns:
        The date of the month's last day.
    """
    return datetime.date(
        month[0], month[1], calendar.monthrange(month[0], month[1])[1]
    )


def total(
    quarters: Sequence[Mapping[str, decimal.Decimal]],
) -> dict[str, decimal.Decimal]:
    """Adds four quarterly statements into the year's statement.

    Args:
        quarters: The statements of Q1 to Q4, sharing their lines.

    Returns:
        Each line summed over the quarters.
    """
    return {
        line: sum((quarter[line] for quarter in quarters), decimal.Decimal(0))
        for line in quarters[0]
    }


def variants(title: str) -> tuple[str, ...]:
    """Lists names that could be mistaken for an entity's name.

    Args:
        title: The entity's printed name, at least two words.

    Returns:
        Look-alike names: a spelled-out suffix, a toggled plural, an
        added "International" and a doubled letter in the first word.
    """
    stem, *middle, suffix = title.split()
    longer = {"Ltd": "Limited", "Inc": "Incorporated"}.get(suffix, "Co")
    word = middle[-1] if middle else stem
    toggled = word[:-1] if word.endswith("s") else f"{word}s"
    plural = [stem, *middle[:-1], toggled] if middle else [toggled]
    doubled = stem[:2] + stem[1:]
    return (
        " ".join([stem, *middle, longer]),
        " ".join([*plural, suffix]),
        " ".join([stem, *middle, "International", suffix]),
        " ".join([doubled, *middle, suffix]),
    )


@dataclasses.dataclass(frozen=True, slots=True)
class Entity:
    """One reporting entity in the universe.

    Attributes:
        name: The one-word identifier facts refer to.
        title: The printed name questions use.
        role: "parent", "subsidiary", "associate", "lookalike" or
            "decoy".
        currency: The ISO currency code it reports in.
        scale: The unit it reports in, such as "lakhs".
        group: The name of its group's parent, or None outside a group.
        stake: The percentage its parent holds; 100 for a parent.
        listed: True when listed, so its Q4 is a balancing figure.
        restricted: True when row-level security hides its rows.
        twin: For a look-alike, the name of the entity it resembles.
    """

    name: str
    title: str
    role: str
    currency: str
    scale: str
    group: str | None = None
    stake: int = 100
    listed: bool = False
    restricted: bool = False
    twin: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Traps:
    """The defects planted on purpose, each feeding a family.

    Attributes:
        restatements: Entity and year pairs a later filing restated.
        discontinued: Entity and year pairs with discontinued
            operations.
        losses: Entity and year pairs with a standalone loss.
        missing: Entity and year pairs with no filing at all.
        restricted: Names of entities behind row-level security.
        lookalikes: Names of entities named like another entity.
    """

    restatements: tuple[tuple[str, str], ...] = ()
    discontinued: tuple[tuple[str, str], ...] = ()
    losses: tuple[tuple[str, str], ...] = ()
    missing: tuple[tuple[str, str], ...] = ()
    restricted: tuple[str, ...] = ()
    lookalikes: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Ledger:
    """A generated universe: its entities, facts and planted traps.

    Attributes:
        entities: Every filer, parents first within each group, then
            the look-alikes. Decoys come lazily from the haystack.
        facts: Every fact, in entity, year, basis and period order.
            A restated value appears twice: as first reported, and
            with restated set from the later filing.
        traps: What was planted, and where.
    """

    entities: tuple[Entity, ...]
    facts: tuple[values.Fact, ...]
    traps: Traps


@dataclasses.dataclass(frozen=True, slots=True)
class Universe:
    """The specification of a synthetic universe, and its generator.

    Attributes:
        seed: The seed every random choice derives from.
        start: The month the fiscal year starts in, from 1 to 12.
        years: The fiscal years, such as "FY2025" for the year that
            ends in 2025.
        periods: The period labels filed each year: Q1 to Q4 and FY.
        groups: How many groups of companies to found.
        size: The smallest and largest number of entities in a group,
            counting the parent, its subsidiaries and its associates.
        decoys: How many decoy names the haystack yields.
        lines: The canonical line items every statement carries.
        bases: The bases parents file on; others file standalone.
        units: The reporting units allowed per lowercase currency
            code. The first currency is the home currency; the last
            group reports in the last currency.
        traps: How many of each trap to plant.
    """

    seed: int = 7
    start: int = 4
    years: tuple[str, ...] = ("FY2023", "FY2024", "FY2025")
    periods: tuple[str, ...] = PERIODS
    groups: int = 6
    size: tuple[int, int] = (3, 9)
    decoys: int = 100000
    lines: tuple[str, ...] = LINES
    bases: tuple[str, ...] = BASES
    units: Mapping[str, tuple[str, ...]] = dataclasses.field(
        default_factory=UNITS.copy
    )
    traps: Mapping[str, int] = dataclasses.field(default_factory=TRAPS.copy)

    def validate(self) -> None:
        """Checks the specification is one this generator can expand.

        Raises:
            groundwork.core.errors.Invalid: A field is out of range or
                names a period, line, basis or unit it doesn't know.
        """
        problems = [
            not 1 <= self.start <= 12,
            not self.years or not all(YEAR.match(y) for y in self.years),
            not set(self.periods) <= set(PERIODS),
            not set(self.lines) <= set(LINES),
            not set(self.bases) <= set(BASES),
            not self.units,
            not all(u in SCALES for s in self.units.values() for u in s),
            not all(c.upper() in MAGNITUDES for c in self.units),
            not 3 <= self.size[0] <= self.size[1],
            not 0 < self.groups <= len(STEMS),
            not set(self.traps) <= set(TRAPS),
        ]
        if any(problems):
            raise errors.Invalid("universe specification is out of range")

    @classmethod
    def load(cls, path: pathlib.Path) -> "Universe":
        """Reads a universe specification from a YAML file.

        Args:
            path: The specification, such as
                questions/universes/finance.yaml.

        Returns:
            The universe it specifies.

        Raises:
            groundwork.core.errors.Invalid: The file is missing a key
                or holds a value of the wrong type. Ranges are checked
                when the universe is generated.
        """
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        try:
            return cls(
                seed=int(spec["seed"]),
                start=int(spec["fiscal"]["start"]),
                years=tuple(str(year) for year in spec["years"]),
                periods=tuple(str(label) for label in spec["periods"]),
                groups=int(spec["groups"]["count"]),
                size=(
                    int(spec["groups"]["size"]["min"]),
                    int(spec["groups"]["size"]["max"]),
                ),
                decoys=int(spec["decoys"]),
                lines=tuple(str(line) for line in spec["lines"]),
                bases=tuple(str(basis) for basis in spec["bases"]),
                units={
                    str(code): tuple(str(unit) for unit in units)
                    for code, units in spec["units"].items()
                },
                traps={str(k): int(v) for k, v in spec["traps"].items()},
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise errors.Invalid(f"{path}: bad universe: {error}") from error

    def count(self, trap: str) -> int:
        """Says how many of a trap the specification plants.

        Args:
            trap: The trap's name, such as "losses".

        Returns:
            The configured count, or zero when it is not configured.
        """
        return self.traps.get(trap, 0)

    def grain(self, currency: str) -> decimal.Decimal:
        """Gives the smallest amount a currency is reported to.

        Args:
            currency: The ISO currency code, such as "INR".

        Returns:
            One hundredth of the currency's largest reporting unit.
        """
        largest = max(SCALES[unit] for unit in self.units[currency.lower()])
        return largest / 100

    def period(self, year: str, label: str) -> values.Period:
        """Gives the dates of a period in a fiscal year.

        Args:
            year: The fiscal year, such as "FY2025".
            label: "Q1" to "Q4" or "FY".

        Returns:
            The period. FY2025 starting in April runs from 1 April
            2024 to 31 March 2025.
        """
        number = int(year.removeprefix("FY"))
        opening = (number - 1, self.start) if self.start > 1 else (number, 1)
        if label == "FY":
            return values.Period(
                start=first(opening), end=last(shift(opening, 11)), span="FY"
            )
        offset = 3 * QUARTERS.index(label)
        return values.Period(
            start=first(shift(opening, offset)),
            end=last(shift(opening, offset + 2)),
            span="Q",
        )

    def trailing(self, year: str, label: str) -> values.Period:
        """Gives the twelve months that end with a quarter.

        Args:
            year: The fiscal year of the quarter.
            label: The quarter, "Q1" to "Q4".

        Returns:
            The trailing twelve months, with span "TTM".
        """
        end = self.period(year, label).end
        opening = shift((end.year, end.month), -11)
        return values.Period(start=first(opening), end=end, span="TTM")

    def generate(self) -> Ledger:
        """Expands the specification into entities, facts and traps.

        Returns:
            The ledger. The same specification always gives the same
            ledger.

        Raises:
            groundwork.core.errors.Invalid: The specification is out of
                range, or too small to plant the configured traps.
        """
        self.validate()
        rng = random.Random(self.seed)
        entities = self.found(rng)
        entities.extend(self.resemble(rng, entities))
        traps = self.plant(rng, entities)
        entities = [
            dataclasses.replace(
                entity, restricted=entity.name in traps.restricted
            )
            for entity in entities
        ]
        books = self.draft(rng, entities, traps)
        facts = list(self.report(entities, books, traps))
        return Ledger(
            entities=tuple(entities), facts=tuple(facts), traps=traps
        )

    def found(self, rng: random.Random) -> list[Entity]:
        """Founds the groups: a parent, subsidiaries and associates.

        Args:
            rng: The universe's random source.

        Returns:
            The group entities, each parent before its members.
        """
        currencies = [code.upper() for code in self.units]
        entities: list[Entity] = []
        for index, stem in enumerate(rng.sample(STEMS, self.groups)):
            final = index == self.groups - 1 and self.groups > 1
            currency = currencies[-1] if final else currencies[0]
            ending = "Inc" if currency == "USD" else "Ltd"
            units = self.units[currency.lower()]
            parent = slug(f"{stem} Holdings {ending}")
            entities.append(
                Entity(
                    name=parent,
                    title=f"{stem} Holdings {ending}",
                    role="parent",
                    currency=currency,
                    scale=rng.choice(units),
                    group=parent,
                    listed=True,
                )
            )
            size = rng.randint(*self.size)
            partners = (size - 1) // 4
            for position, sector in enumerate(rng.sample(SECTORS, size - 1)):
                associate = position >= size - 1 - partners
                title = " ".join(
                    [stem, sector, *(["Ventures"] if associate else [])]
                )
                entities.append(
                    Entity(
                        name=slug(f"{title} {ending}"),
                        title=f"{title} {ending}",
                        role="associate" if associate else "subsidiary",
                        currency=currency,
                        scale=rng.choice(units),
                        group=parent,
                        stake=(
                            rng.randint(20, 49)
                            if associate
                            else rng.choice((51, 60, 74, 76, 80, 90, 100))
                        ),
                    )
                )
        return entities

    def resemble(
        self, rng: random.Random, entities: Sequence[Entity]
    ) -> list[Entity]:
        """Founds independent filers named like group entities.

        Args:
            rng: The universe's random source.
            entities: The group entities to imitate.

        Returns:
            The look-alikes, as many as the lookalikes trap asks for.

        Raises:
            groundwork.core.errors.Invalid: Too few distinct names.
        """
        taken = {entity.title for entity in entities}
        names = {entity.name for entity in entities}
        pairs = [(e, v) for e in entities for v in variants(e.title)]
        rng.shuffle(pairs)
        found: list[Entity] = []
        for original, title in pairs:
            if len(found) == self.count("lookalikes"):
                break
            if title in taken or slug(title) in names:
                continue
            taken.add(title)
            names.add(slug(title))
            found.append(
                Entity(
                    name=slug(title),
                    title=title,
                    role="lookalike",
                    currency=original.currency,
                    scale=rng.choice(self.units[original.currency.lower()]),
                    listed=rng.random() < 0.5,
                    twin=original.name,
                )
            )
        if len(found) < self.count("lookalikes"):
            raise errors.Invalid("too few names to plant look-alikes")
        return found

    def plant(self, rng: random.Random, entities: Sequence[Entity]) -> Traps:
        """Chooses where each trap goes.

        Restricted entities and losses go to subsidiaries. Restatements,
        discontinued operations and missing filings go to distinct
        look-alikes, which stand outside every group, so no
        consolidated figure depends on them.

        Args:
            rng: The universe's random source.
            entities: Every filer.

        Returns:
            The planted traps.

        Raises:
            groundwork.core.errors.Invalid: Too few subsidiaries,
                look-alikes or years to plant the configured traps.
        """
        subsidiaries = [e.name for e in entities if e.role == "subsidiary"]
        independents = [e.name for e in entities if e.role == "lookalike"]
        restated = self.count("restatements")
        gone = self.count("discontinued")
        hosts = restated + gone + self.count("missing")
        pairs = [(name, year) for name in subsidiaries for year in self.years]
        if (
            len(subsidiaries) < self.count("restricted")
            or len(pairs) < self.count("losses")
            or len(independents) < hosts
            or (restated and len(self.years) < 2)
        ):
            raise errors.Invalid("the universe is too small for its traps")
        chosen = rng.sample(independents, hosts)
        return Traps(
            restatements=tuple(
                (name, rng.choice(self.years[:-1]))
                for name in chosen[:restated]
            ),
            discontinued=tuple(
                (name, rng.choice(self.years))
                for name in chosen[restated : restated + gone]
            ),
            losses=tuple(rng.sample(pairs, self.count("losses"))),
            missing=tuple(
                (name, rng.choice(self.years))
                for name in chosen[restated + gone :]
            ),
            restricted=tuple(
                rng.sample(subsidiaries, self.count("restricted"))
            ),
            lookalikes=tuple(independents),
        )

    def draw(
        self,
        rng: random.Random,
        entity: Entity,
        revenue: decimal.Decimal,
        trap: str = "",
    ) -> dict[str, decimal.Decimal]:
        """Draws one standalone quarterly statement.

        Args:
            rng: The universe's random source.
            entity: The filer.
            revenue: The quarter's expected revenue in base units.
            trap: "loss" for a loss-making quarter, "discontinued" to
                add discontinued operations, or empty.

        Returns:
            Every line of the statement, in base units, satisfying the
            statement identities exactly.
        """
        grain = self.grain(entity.currency)
        zero = decimal.Decimal(0)
        sales = quantize(
            revenue * decimal.Decimal(rng.uniform(0.9, 1.1)), grain
        )
        loss = trap == "loss"
        margin = -rng.uniform(0.05, 0.15) if loss else rng.uniform(0.08, 0.2)
        operating = quantize(sales * decimal.Decimal(margin), grain)
        exceptional = zero
        if not loss and rng.random() < 0.2:
            cut = decimal.Decimal(rng.uniform(0.05, 0.3))
            exceptional = -quantize(operating * cut, grain)
        pbt = operating + exceptional
        tax = quantize(pbt * decimal.Decimal(rng.uniform(0.22, 0.3)), grain)
        statement = {
            "revenue": sales,
            "exceptional": exceptional,
            "associates": zero,
            "pbt": pbt,
            "tax": tax,
            "pat": pbt - tax,
            "owners": pbt - tax,
            "minority": zero,
        }
        if trap == "discontinued":
            cut = decimal.Decimal(rng.uniform(0.1, 0.4))
            statement["discontinued"] = -quantize((pbt - tax) * cut, grain)
            statement["pat"] += statement["discontinued"]
            statement["owners"] = statement["pat"]
        return statement

    def draft(
        self,
        rng: random.Random,
        entities: Sequence[Entity],
        traps: Traps,
    ) -> dict[tuple[str, str, str], list[dict[str, decimal.Decimal]]]:
        """Draws every filer's quarterly statements, year by year.

        Args:
            rng: The universe's random source.
            entities: Every filer.
            traps: Where losses and discontinued operations go.

        Returns:
            The four quarterly statements per entity, year and basis,
            where the basis is "standalone", "consolidated" or
            "reported" for the original version of a restated year.
        """
        books: dict[tuple[str, str, str], list[dict[str, decimal.Decimal]]]
        books = {}
        for entity in entities:
            low, high = MAGNITUDES[entity.currency]
            revenue = decimal.Decimal(rng.uniform(low, high))
            if entity.role == "parent":
                revenue *= 3
            for year in self.years:
                key = (entity.name, year)
                trap = "loss" if key in traps.losses else ""
                trap = "discontinued" if key in traps.discontinued else trap
                books[(entity.name, year, "standalone")] = [
                    self.draw(rng, entity, revenue, trap) for _ in QUARTERS
                ]
                revenue *= decimal.Decimal(rng.uniform(0.9, 1.2))
        for name, year in traps.restatements:
            quarters = books[(name, year, "standalone")]
            books[(name, year, "reported")] = list(quarters)
            index = rng.randrange(len(quarters))
            entity = next(e for e in entities if e.name == name)
            revised = quarters[index]["revenue"] * decimal.Decimal("0.92")
            quarters[index] = self.draw(rng, entity, revised)
        if "consolidated" in self.bases:
            self.consolidate(entities, books)
        return books

    def consolidate(
        self,
        entities: Sequence[Entity],
        books: dict[tuple[str, str, str], list[dict[str, decimal.Decimal]]],
    ) -> None:
        """Adds each parent's consolidated statements to the books.

        A consolidated statement adds the parent's and subsidiaries'
        standalone lines in full, adds the parent's share of each
        associate's profit, and attributes the subsidiaries' profit
        outside the parent's stake to non-controlling interests.

        Args:
            entities: Every filer.
            books: The standalone statements; consolidated statements
                are added to it in place.
        """
        parents = [entity for entity in entities if entity.role == "parent"]
        for parent in parents:
            grain = self.grain(parent.currency)
            members = [e for e in entities if e.group == parent.name]
            for year in self.years:
                quarters = []
                for index in range(len(QUARTERS)):
                    parts = [
                        (e, books[(e.name, year, "standalone")][index])
                        for e in members
                    ]
                    quarters.append(combine(parts, grain))
                books[(parent.name, year, "consolidated")] = quarters

    def report(
        self,
        entities: Sequence[Entity],
        books: Mapping[tuple[str, str, str], list[dict[str, decimal.Decimal]]],
        traps: Traps,
    ) -> Iterator[values.Fact]:
        """Turns the books into facts, as filings would report them.

        Args:
            entities: Every filer.
            books: The quarterly statements from draft.
            traps: Which years are missing and which were restated.

        Yields:
            Every fact, skipping missing filings. A restated year
            yields its first-reported facts, then the changed facts
            again with restated set.
        """
        for entity in entities:
            for year in self.years:
                if (entity.name, year) in traps.missing:
                    continue
                for basis in self.bases:
                    quarters = books.get((entity.name, year, basis))
                    if quarters is None:
                        continue
                    original = books.get((entity.name, year, "reported"))
                    if basis != "standalone" or original is None:
                        yield from self.file(entity, year, basis, quarters)
                        continue
                    yield from self.file(entity, year, basis, original)
                    yield from self.file(
                        entity, year, basis, quarters, original
                    )

    def file(
        self,
        entity: Entity,
        year: str,
        basis: str,
        quarters: Sequence[Mapping[str, decimal.Decimal]],
        original: Sequence[Mapping[str, decimal.Decimal]] | None = None,
    ) -> Iterator[values.Fact]:
        """Writes one year's statements on one basis as facts.

        Args:
            entity: The filer.
            year: The fiscal year.
            basis: "standalone" or "consolidated".
            quarters: The four quarterly statements.
            original: For a restatement, the statements first reported;
                only periods whose statement changed are then written,
                with restated set.

        Yields:
            One fact per period and line, with Q4 marked derived for a
            listed filer.
        """
        statements = dict(zip(QUARTERS, quarters))
        statements["FY"] = total(quarters)
        earlier: dict[str, Mapping[str, decimal.Decimal]] = {}
        if original is not None:
            earlier = dict(zip(QUARTERS, original))
            earlier["FY"] = total(original)
        filing = "restated" if original is not None else "original"
        document = digest(f"{entity.name}/{year}/{basis}/{filing}")
        taxonomy = TAXONOMIES[entity.currency]
        for label in self.periods:
            statement = statements[label]
            if original is not None and earlier[label] == statement:
                continue
            period = self.period(year, label)
            if label == "Q4" and entity.listed:
                period = dataclasses.replace(period, derived=True)
            for line in (*self.lines, "discontinued"):
                if line not in statement:
                    continue
                yield values.Fact(
                    entity=entity.name,
                    basis=basis,
                    period=period,
                    line=line,
                    value=statement[line],
                    currency=entity.currency,
                    element=f"{taxonomy}:{ELEMENTS[line]}",
                    label=LABELS[line],
                    scale=entity.scale,
                    document=document,
                    text=printed(statement[line], entity.scale),
                    restated=original is not None,
                )

    def haystack(self) -> Iterator[Entity]:
        """Yields decoy entities lazily, for needle questions.

        Decoys file nothing; they fill the entity directory so a needle
        must be found among many similar names.

        Yields:
            As many distinct decoys as the specification asks for,
            always the same ones for the same seed.

        Raises:
            groundwork.core.errors.Invalid: The specification is out of
                range, or asks for more decoys than the name space can
                supply.
        """
        self.validate()
        space = len(SYLLABLES) ** 3 * len(SECTORS) * len(SUFFIXES)
        if self.decoys > space // 2:
            raise errors.Invalid("too many decoys for the name space")
        rng = random.Random(f"{self.seed}/decoys")
        seen: set[str] = set()
        currencies = [code.upper() for code in self.units]
        while len(seen) < self.decoys:
            stem = "".join(rng.choices(SYLLABLES, k=3)).capitalize()
            title = f"{stem} {rng.choice(SECTORS)} {rng.choice(SUFFIXES)}"
            if title in seen:
                continue
            seen.add(title)
            currency = rng.choice(currencies)
            yield Entity(
                name=slug(title),
                title=title,
                role="decoy",
                currency=currency,
                scale=rng.choice(self.units[currency.lower()]),
            )


def combine(
    parts: Sequence[tuple[Entity, Mapping[str, decimal.Decimal]]],
    grain: decimal.Decimal,
) -> dict[str, decimal.Decimal]:
    """Consolidates one quarter of a group's standalone statements.

    Args:
        parts: Each group entity with its standalone statement; the
            parent, its subsidiaries and its associates.
        grain: The group currency's grain.

    Returns:
        The consolidated statement, satisfying every identity exactly.
    """
    zero = decimal.Decimal(0)
    controlled = [(e, s) for e, s in parts if e.role != "associate"]
    share = sum(
        (
            quantize(s["pat"] * e.stake / 100, grain)
            for e, s in parts
            if e.role == "associate"
        ),
        zero,
    )
    minority = sum(
        (
            quantize(s["pat"] * (100 - e.stake) / 100, grain)
            for e, s in controlled
            if e.role == "subsidiary"
        ),
        zero,
    )
    statement = {
        line: sum((s[line] for _, s in controlled), zero)
        for line in ("revenue", "exceptional", "pbt", "tax")
    }
    statement["associates"] = share
    statement["pbt"] += share
    statement["pat"] = statement["pbt"] - statement["tax"]
    statement["minority"] = minority
    statement["owners"] = statement["pat"] - minority
    return statement
