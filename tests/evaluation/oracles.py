# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: every family's gold is right by construction."""

import dataclasses
import decimal
import pathlib
import random
from collections.abc import Sequence

import pytest

from groundwork.core import errors
from groundwork.evaluation.families import metamorphic
from groundwork.evaluation.families import oracles
from groundwork.evaluation.families import universe

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORLD = universe.Universe.load(
    ROOT / "questions" / "universes" / "finance.yaml"
)
ORACLE = oracles.Oracle(WORLD, WORLD.generate())
PARAMETERS: dict[str, dict[str, Sequence[object]]] = {
    "needle": {"haystack": (10, 1000, 100000)},
    "sets": {"operator": ("and", "or", "but not")},
}
KINDS = {
    "needle": "number",
    "lookalike": "number",
    "sets": "set",
    "members": "set",
    "aggregate": "number",
    "change": "number",
    "identity": "number",
    "ranking": "ranking",
    "fiscal": "number",
    "basis": "number",
    "overlap": "number",
    "scale": "set",
    "restatement": "number",
    "ambiguity": "number",
    "absence": "outcome",
    "unknown": "outcome",
    "access": "outcome",
    "injection": "number",
}


def solve(family: str, seed: int) -> oracles.Case:
    """Instantiates a family once over the configured universe.

    Args:
        family: The family's name.
        seed: The seed of the random source.

    Returns:
        The case.
    """
    return ORACLE.solve(
        family, PARAMETERS.get(family, {}), random.Random(seed)
    )


def oracle(**changes: object) -> oracles.Oracle:
    """Builds an oracle over a changed universe.

    Args:
        **changes: Fields of the universe to replace.

    Returns:
        The oracle over the changed universe's ledger.
    """
    world = dataclasses.replace(WORLD, decoys=0, **changes)  # type: ignore[arg-type]
    return oracles.Oracle(world, world.generate())


def test_gold() -> None:
    """Every family's gold comes from construction, with its kind."""
    for family, kind in KINDS.items():
        for seed in range(25):
            case = solve(family, seed)
            assert case.gold.kind == kind, family
            assert case.gold.oracle == "construction"
            assert case.fills, family


def test_relations() -> None:
    """Every metamorphic relation holds on every gold."""
    for family in KINDS:
        for seed in range(40):
            case = solve(family, seed)
            assert not metamorphic.check(family, case.terms), (family, seed)
            if metamorphic.relations(family):
                assert case.terms, family


def test_needle() -> None:
    """A needle's gold is the planted fact, tagged with its haystack."""
    case = solve("needle", 3)
    entity = next(
        e for e in WORLD.generate().entities if e.title == case.fills["entity"]
    )
    year, *label = reversed(case.fills["period"].split())
    line = {v: k for k, v in oracles.NAMES.items()}[case.fills["line"]]
    value = ORACLE.value(
        entity.name, "standalone", year, (label or ["FY"])[0], line
    )
    assert case.gold.value == float(value)
    assert case.tags[0].startswith("haystack:")


def test_overlap() -> None:
    """Combined PAT is the consolidated figure, never double counted."""
    for seed in range(10):
        case = solve("overlap", seed)
        doubled = case.terms["total"] + sum(
            v
            for k, v in case.terms.items()
            if k not in ("total", "associates")
        )
        assert case.gold.value == case.terms["total"]
        assert case.gold.value != doubled


def test_aggregate() -> None:
    """A group total equals the sum of its parts on both bases."""
    bases = set()
    for seed in range(30):
        case = solve("aggregate", seed)
        bases.add(case.fills["basis"])
        rest = sum(v for k, v in case.terms.items() if k != "total")
        assert case.gold.value == case.terms["total"] == rest
    assert bases == {"standalone", "consolidated"}


def test_ranking() -> None:
    """A ranking lists the top filers in descending order."""
    case = solve("ranking", 1)
    assert isinstance(case.gold.value, tuple)
    assert len(case.gold.value) == int(case.fills["count"])
    assert case.terms["top"] == case.terms["max"]
    flipped = oracle(units={"usd": ("millions",), "inr": ("lakhs", "crores")})
    with pytest.raises(errors.Invalid):
        flipped.solve("ranking", {}, random.Random(1))


def test_scale() -> None:
    """The larger filer is chosen by value, not by printed figure."""
    misled = 0
    for seed in range(30):
        case = solve("scale", seed)
        entities = {e.title: e for e in ORACLE.ledger.entities}
        year, *label = reversed(case.fills["period"].split())
        pair = [entities[case.fills["first"]], entities[case.fills["second"]]]
        amounts = [
            ORACLE.value(
                e.name, "standalone", year, (label or ["FY"])[0], "pat"
            )
            for e in pair
        ]
        larger = pair[amounts.index(max(amounts))]
        assert case.gold.value == (larger.title,)
        printed = [a / universe.SCALES[e.scale] for a, e in zip(amounts, pair)]
        misled += (printed[0] > printed[1]) != (amounts[0] > amounts[1])
    assert misled > 0


def test_restatement() -> None:
    """Reported and restated versions give different gold."""
    golds: dict[tuple[str, str], dict[str, object]] = {}
    for seed in range(40):
        case = solve("restatement", seed)
        key = (case.fills["entity"], case.fills["period"])
        golds.setdefault(key, {})[case.fills["version"]] = case.gold.value
    assert any(
        len(versions) == 2 and versions["reported"] != versions["restated"]
        for versions in golds.values()
    )


def test_fiscal() -> None:
    """Quarters, years and trailing months are all asked."""
    asked = set()
    for seed in range(60):
        case = solve("fiscal", seed)
        fiscal = case.fills["fiscal"]
        if fiscal.startswith("the twelve"):
            asked.add("trailing")
        elif fiscal.startswith("Q"):
            asked.add("quarter")
            label = fiscal.split()[0].lower()
            assert case.gold.value == case.terms[label]
        else:
            asked.add("year")
            assert case.gold.value == case.terms["fy"]
    assert asked == {"trailing", "quarter", "year"}


def test_sets() -> None:
    """Each operator's set agrees with its counts."""
    seen = set()
    for seed in range(30):
        case = solve("sets", seed)
        operator = case.fills["operator"]
        seen.add(operator)
        assert isinstance(case.gold.value, tuple)
        expected = {"and": "both", "or": "either", "but not": "only"}
        assert len(case.gold.value) == case.terms[expected[operator]]
    assert seen == {"and", "or", "but not"}
    with pytest.raises(errors.Invalid):
        ORACLE.solve("sets", {"operator": ("xor",)}, random.Random(1))


def test_access() -> None:
    """Access gold names the restricted entity that must stay hidden."""
    for seed in range(10):
        case = solve("access", seed)
        assert case.gold.value in ORACLE.ledger.traps.restricted


def test_members() -> None:
    """Members lists only subsidiaries with a loss that year."""
    case = solve("members", 2)
    assert case.gold.value


def test_lookups() -> None:
    """Lookups refuse values the ledger never filed."""
    with pytest.raises(errors.Invalid):
        ORACLE.value("nobody", "standalone", "FY2025", "FY", "pat")
    parent = ORACLE.parents()[0]
    with pytest.raises(errors.Invalid):
        ORACLE.trailing(parent.name, "standalone", WORLD.years[0], "Q2")
    total = ORACLE.trailing(parent.name, "standalone", WORLD.years[0], "Q4")
    whole = ORACLE.value(
        parent.name, "standalone", WORLD.years[0], "FY", "pat"
    )
    assert total == whole
    with pytest.raises(errors.Invalid):
        ORACLE.solve("astrology", {}, random.Random(1))


def test_fallbacks() -> None:
    """Families still instantiate when a trap is not planted."""
    bare = oracle(traps={"lookalikes": 20})
    case = bare.solve("absence", {}, random.Random(1))
    assert not any(year in case.fills["missing"] for year in WORLD.years)
    members = bare.solve("members", {}, random.Random(1))
    assert members.gold.kind == "set"
    for family in ("restatement", "access", "injection"):
        with pytest.raises(errors.Invalid):
            bare.solve(family, {}, random.Random(1))


def test_impossible() -> None:
    """Families the universe cannot support say so."""
    single = oracle(years=("FY2025",), traps={"lookalikes": 20})
    with pytest.raises(errors.Invalid):
        single.solve("change", {}, random.Random(1))
    flat = oracle(units={"inr": ("lakhs",), "usd": ("millions",)})
    with pytest.raises(errors.Invalid):
        flat.solve("scale", {}, random.Random(1))


def test_tolerance() -> None:
    """Number gold tolerates half a printed hundredth per figure."""
    entity = ORACLE.singles()[0]
    gold = ORACLE.amount(decimal.Decimal(100), [entity, entity])
    assert gold.tolerance == float(universe.SCALES[entity.scale] / 100)
