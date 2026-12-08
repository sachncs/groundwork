# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the synthetic universe keeps its identities and its traps."""

import collections
import dataclasses
import datetime
import decimal
import itertools
import pathlib
import tempfile

import hypothesis
import pytest
from hypothesis import strategies

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.families import universe

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = ROOT / "questions" / "universes" / "finance.yaml"
WORLD = universe.Universe.load(SPEC)
LEDGER = WORLD.generate()
ZERO = decimal.Decimal(0)


def statements(
    ledger: universe.Ledger,
) -> dict[tuple[object, ...], dict[str, decimal.Decimal]]:
    """Groups facts into statements, one per filing of a period.

    Args:
        ledger: A generated ledger.

    Returns:
        Lines by entity, basis, period dates and restated flag.
    """
    grouped: dict[tuple[object, ...], dict[str, decimal.Decimal]]
    grouped = collections.defaultdict(dict)
    for fact in ledger.facts:
        key = (
            fact.entity,
            fact.basis,
            fact.period.start,
            fact.period.end,
            fact.restated,
        )
        grouped[key][fact.line] = fact.value
    return grouped


def latest(
    ledger: universe.Ledger,
) -> dict[tuple[object, ...], decimal.Decimal]:
    """Indexes the latest value of every fact.

    Args:
        ledger: A generated ledger.

    Returns:
        Values by entity, basis, period dates and line, with restated
        values replacing the ones first reported.
    """
    found: dict[tuple[object, ...], decimal.Decimal] = {}
    for fact in sorted(ledger.facts, key=lambda f: f.restated):
        key = (fact.entity, fact.basis, fact.period.start, fact.period.end)
        found[(*key, fact.line)] = fact.value
    return found


def balanced(world: universe.Universe, ledger: universe.Ledger) -> None:
    """Asserts every identity holds exactly in a ledger.

    Args:
        world: The universe specification.
        ledger: The ledger it generated.
    """
    for key, lines in statements(ledger).items():
        gone = lines.get("discontinued", ZERO)
        assert lines["pbt"] - lines["tax"] + gone == lines["pat"], key
        assert lines["owners"] + lines["minority"] == lines["pat"], key
    index = latest(ledger)
    filers = {(f.entity, f.basis) for f in ledger.facts}
    for (name, basis), year in itertools.product(filers, world.years):
        if (name, year) in ledger.traps.missing:
            continue
        for line in world.lines:
            quarters = [
                index[(name, basis, p.start, p.end, line)]
                for p in (world.period(year, q) for q in universe.QUARTERS)
            ]
            whole = world.period(year, "FY")
            assert (
                sum(quarters)
                == index[(name, basis, whole.start, whole.end, line)]
            )
    consolidated(world, ledger, index)


def consolidated(
    world: universe.Universe,
    ledger: universe.Ledger,
    index: dict[tuple[object, ...], decimal.Decimal],
) -> None:
    """Asserts each parent's consolidated PAT includes its members.

    Args:
        world: The universe specification.
        ledger: The generated ledger.
        index: The latest value of every fact.
    """
    for parent in (e for e in ledger.entities if e.role == "parent"):
        members = [
            e.name
            for e in ledger.entities
            if e.group == parent.name and e.role != "associate"
        ]
        for year, label in itertools.product(world.years, world.periods):
            period = world.period(year, label)
            dates = (period.start, period.end)
            whole = index[(parent.name, "consolidated", *dates, "pat")]
            share = index[(parent.name, "consolidated", *dates, "associates")]
            parts = sum(
                index[(name, "standalone", *dates, "pat")] for name in members
            )
            assert whole == parts + share


def test_identities() -> None:
    """Every statement in the configured universe balances exactly."""
    balanced(WORLD, LEDGER)


@hypothesis.given(strategies.integers(min_value=0, max_value=10**6))
@hypothesis.settings(max_examples=12, deadline=None)
def test_seeds(seed: int) -> None:
    """Identities hold for any seed, not just the configured one.

    Args:
        seed: The universe seed Hypothesis draws.
    """
    world = dataclasses.replace(WORLD, seed=seed, decoys=0)
    balanced(world, world.generate())


def test_traps() -> None:
    """Each trap is planted exactly as many times as configured."""
    traps = LEDGER.traps
    assert len(traps.restatements) == WORLD.traps["restatements"] == 2
    assert len(traps.discontinued) == WORLD.traps["discontinued"] == 1
    assert len(traps.losses) == WORLD.traps["losses"] == 8
    assert len(traps.missing) == WORLD.traps["missing"] == 5
    assert len(traps.restricted) == WORLD.traps["restricted"] == 3
    assert len(traps.lookalikes) == WORLD.traps["lookalikes"] == 20
    roles = {entity.name: entity.role for entity in LEDGER.entities}
    assert all(roles[name] == "subsidiary" for name in traps.restricted)
    restricted = {e.name for e in LEDGER.entities if e.restricted}
    assert restricted == set(traps.restricted)


def test_losses() -> None:
    """Only the planted years show a standalone loss."""
    index = latest(LEDGER)
    found = set()
    for entity, year in itertools.product(LEDGER.entities, WORLD.years):
        period = WORLD.period(year, "FY")
        key = (entity.name, "standalone", period.start, period.end, "pat")
        if key in index and index[key] < 0:
            found.add((entity.name, year))
    assert found == set(LEDGER.traps.losses)


def test_missing() -> None:
    """A missing filing leaves no fact for its entity and year."""
    for name, year in LEDGER.traps.missing:
        whole = WORLD.period(year, "FY")
        assert not [
            fact
            for fact in LEDGER.facts
            if fact.entity == name
            and whole.start <= fact.period.start <= whole.end
        ]


def test_restatements() -> None:
    """A restated year has two versions, and only it is restated."""
    restated = {
        (fact.entity, fact.period.span)
        for fact in LEDGER.facts
        if fact.restated
    }
    names = {name for name, _ in LEDGER.traps.restatements}
    assert {name for name, _ in restated} == names
    assert {span for _, span in restated} == {"Q", "FY"}
    for name, year in LEDGER.traps.restatements:
        whole = WORLD.period(year, "FY")
        versions = {
            fact.value
            for fact in LEDGER.facts
            if fact.entity == name
            and fact.line == "pat"
            and fact.period == whole
        }
        assert len(versions) == 2


def test_discontinued() -> None:
    """Discontinued operations appear only where they were planted."""
    hosts = set()
    for fact in LEDGER.facts:
        if fact.line == "discontinued":
            whole = next(
                WORLD.period(year, "FY")
                for year in WORLD.years
                if WORLD.period(year, "FY").start
                <= fact.period.start
                <= WORLD.period(year, "FY").end
            )
            hosts.add((fact.entity, whole.end.year))
            assert fact.value < 0
    planted = {
        (name, int(year[2:])) for name, year in LEDGER.traps.discontinued
    }
    assert hosts == planted


def test_lookalikes() -> None:
    """Look-alikes resemble a group entity without sharing its name."""
    names = {entity.name: entity for entity in LEDGER.entities}
    assert len(names) == len(LEDGER.entities)
    titles = [entity.title for entity in LEDGER.entities]
    assert len(set(titles)) == len(titles)
    for name in LEDGER.traps.lookalikes:
        entity = names[name]
        assert entity.role == "lookalike" and entity.twin in names
        assert entity.title in universe.variants(names[entity.twin].title)


def test_variants() -> None:
    """Variants change a suffix, a plural, a word or a letter."""
    assert universe.variants("Acme Holdings Ltd") == (
        "Acme Holdings Limited",
        "Acme Holding Ltd",
        "Acme Holdings International Ltd",
        "Accme Holdings Ltd",
    )
    assert universe.variants("Acme Inc")[:2] == (
        "Acme Incorporated",
        "Acmes Inc",
    )
    assert universe.variants("Acme Power Corp")[0] == "Acme Power Co"


def test_scale() -> None:
    """Values are in base units and print exactly in their scale."""
    for fact in LEDGER.facts:
        assert fact.scale in WORLD.units[fact.currency.lower()]
        assert fact.value % WORLD.grain(fact.currency) == 0
        assert fact.text is not None
        negative = fact.text.startswith("(")
        digits = decimal.Decimal(fact.text.strip("()").replace(",", ""))
        amount = -digits if negative else digits
        assert amount * universe.SCALES[fact.scale] == fact.value
    scales = {(e.currency, e.scale) for e in LEDGER.entities}
    assert {"lakhs", "crores"} <= {scale for _, scale in scales}
    assert universe.printed(decimal.Decimal(-123400000), "crores") == "(12.34)"


def test_elements() -> None:
    """Facts map to Ind AS in rupees and to IFRS in dollars."""
    for fact in LEDGER.facts:
        prefix = "ind-as:" if fact.currency == "INR" else "ifrs-full:"
        assert fact.element.startswith(prefix)
        assert fact.label == universe.LABELS[fact.line]


def test_derived() -> None:
    """Q4 is derived exactly for listed filers."""
    listed = {e.name: e.listed for e in LEDGER.entities}
    for fact in LEDGER.facts:
        fourth = fact.period.span == "Q" and fact.period.end.month == 3
        assert fact.period.derived == (fourth and listed[fact.entity])


def test_periods() -> None:
    """Fiscal periods follow an April start, or the calendar."""
    assert WORLD.period("FY2025", "FY") == values.Period(
        start=datetime.date(2024, 4, 1),
        end=datetime.date(2025, 3, 31),
        span="FY",
    )
    third = WORLD.period("FY2025", "Q3")
    assert (third.start, third.end) == (
        datetime.date(2024, 10, 1),
        datetime.date(2024, 12, 31),
    )
    trailing = WORLD.trailing("FY2025", "Q3")
    assert (trailing.start, trailing.span) == (
        datetime.date(2024, 1, 1),
        "TTM",
    )
    calendar = dataclasses.replace(WORLD, start=1)
    assert calendar.period("FY2025", "Q4").end == datetime.date(2025, 12, 31)


def test_determinism() -> None:
    """The same seed gives the same ledger; another seed does not."""
    assert WORLD.generate() == LEDGER
    other = dataclasses.replace(WORLD, seed=WORLD.seed + 1).generate()
    assert other.facts != LEDGER.facts


def test_haystack() -> None:
    """Decoys come lazily, distinct, and the same for the same seed."""
    world = dataclasses.replace(WORLD, decoys=500)
    decoys = list(world.haystack())
    assert len(decoys) == 500
    assert len({decoy.title for decoy in decoys}) == 500
    assert all(decoy.role == "decoy" for decoy in decoys)
    assert decoys == list(world.haystack())
    first = next(iter(WORLD.haystack()))
    assert first.name == decoys[0].name
    with pytest.raises(errors.Invalid):
        next(dataclasses.replace(WORLD, decoys=10**7).haystack())


def test_invalid() -> None:
    """Out-of-range specifications and malformed files are refused."""
    for change in (
        {"start": 13},
        {"years": ("2025",)},
        {"periods": ("H1",)},
        {"units": {"inr": ("bushels",)}},
        {"units": {"eur": ("millions",)}},
        {"groups": 0},
    ):
        with pytest.raises(errors.Invalid):
            dataclasses.replace(WORLD, **change).generate()
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "finance.yaml"
        path.write_text("seed: 7\n", encoding="utf-8")
        with pytest.raises(errors.Invalid):
            universe.Universe.load(path)


def test_small() -> None:
    """A universe too small for its traps says so."""
    for traps in (
        {"restricted": 500},
        {"losses": 5000},
        {"missing": 50},
        {"lookalikes": 1000},
    ):
        world = dataclasses.replace(
            WORLD, traps={**WORLD.traps, **traps}, decoys=0
        )
        with pytest.raises(errors.Invalid):
            world.generate()
    single = dataclasses.replace(WORLD, years=("FY2025",))
    with pytest.raises(errors.Invalid):
        single.generate()


def test_standalone() -> None:
    """Without the consolidated basis, parents file standalone only."""
    world = dataclasses.replace(WORLD, bases=("standalone",), decoys=0)
    ledger = world.generate()
    assert {fact.basis for fact in ledger.facts} == {"standalone"}
    assert world.count("unplanted") == 0
