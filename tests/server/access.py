# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: visibility asks the source as the caller, and remembers."""

from groundwork.core import errors
from groundwork.core import values
from groundwork.server import access
from groundwork.sources import bigquery
from tests.server import fakes

ADA = fakes.ADA
BEN = values.Principal(name="ben@example.com")


class Tick:
    """A clock the test moves by hand.

    Attributes:
        now: The current reading in seconds.
    """

    def __init__(self) -> None:
        """Starts the clock at zero."""
        self.now = 0.0

    def read(self) -> float:
        """Reads the clock.

        Returns:
            The current reading.
        """
        return self.now


class Broken(fakes.Logbook):
    """A source whose authorize fails with a Groundwork error."""

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Fails.

        Args:
            asset: The asset.
            credentials: The credentials.

        Raises:
            groundwork.core.errors.Drift: Always.
        """
        raise errors.Drift(f"{asset.name} as {credentials} is gone")


def table(name: str) -> values.Concept:
    """Builds a concept bound to a warehouse table.

    Args:
        name: The table's qualified name.

    Returns:
        The concept.
    """
    return values.Concept(
        path=f"bigquery/{name}",
        kind="BigQuery Table",
        binding=fakes.binding(name),
    )


def setup(
    cache: float = 300.0,
) -> tuple[access.Access, fakes.Platform, fakes.Issuer, Tick]:
    """Builds an access model over the fake platform.

    Args:
        cache: Seconds a decision is reused.

    Returns:
        The model, platform, issuer and clock.
    """
    platform = fakes.Platform([(f"credentials:{ADA.name}", fakes.ORDERS)])
    source = bigquery.Bigquery(
        "warehouse", fakes.Engine(None, platform), "acme", (), platform.connect
    )
    issuer = fakes.Issuer(denied=("eve@example.com",))
    tick = Tick()
    model = access.Access({"warehouse": source}, issuer, cache, tick.read)
    return model, platform, issuer, tick


def test_bound() -> None:
    """A bound concept is visible when the source grants the caller."""
    model, _, _, _ = setup()
    assert model.visible(ADA, table(fakes.ORDERS))
    assert not model.visible(ADA, table(fakes.SALARIES))
    assert not model.visible(BEN, table(fakes.ORDERS))
    unknown = values.Concept(
        path="x",
        kind="Table",
        binding=values.Binding(source="nowhere", kind="table", name="t"),
    )
    assert not model.visible(ADA, unknown)


def test_cache() -> None:
    """Decisions are reused per caller and asset until they expire."""
    model, platform, issuer, tick = setup()
    view = model.view(ADA)
    assert view(table(fakes.ORDERS)) and not view(table(fakes.SALARIES))
    assert issuer.calls == 1 and platform.asked == 2
    assert model.visible(ADA, table(fakes.ORDERS))
    assert platform.asked == 2 and issuer.calls == 1
    assert not model.visible(BEN, table(fakes.ORDERS))
    assert platform.asked == 3
    tick.now = 301.0
    assert model.visible(ADA, table(fakes.ORDERS))
    assert platform.asked == 4
    off, platform, _, _ = setup(cache=0.0)
    off.visible(ADA, table(fakes.ORDERS))
    off.visible(ADA, table(fakes.ORDERS))
    assert platform.asked == 2 and not off.decisions


def test_capacity() -> None:
    """A full cache drops expired decisions, or all if it must."""
    model, _, _, tick = setup()
    model.decisions = {
        (str(number), "warehouse", "t"): (0.0, True)
        for number in range(access.CAPACITY)
    }
    tick.now = 1000.0
    model.remember(("ada", "warehouse", "t"), tick.now, True)
    assert len(model.decisions) == 1
    model.decisions = {
        (str(number), "warehouse", "t"): (tick.now, True)
        for number in range(access.CAPACITY)
    }
    model.remember(("ada", "warehouse", "t"), tick.now, True)
    assert list(model.decisions) == [("ada", "warehouse", "t")]


def test_failures() -> None:
    """Failures hide the concept and are never remembered."""
    model, _, _, _ = setup()
    eve = values.Principal(name="eve@example.com")
    assert not model.visible(eve, table(fakes.ORDERS))
    assert not model.decisions
    broken = access.Access({"warehouse": Broken("warehouse")}, fakes.Issuer())
    assert not broken.visible(ADA, table(fakes.ORDERS))
    assert not broken.decisions
    bare = access.Access({}, None)
    assert not bare.visible(ADA, table(fakes.ORDERS))
    unissued = access.Access(model.sources, None)
    assert not unissued.visible(ADA, table(fakes.ORDERS))
    term = values.Concept(path="glossary/pat", kind="Reference")
    assert bare.visible(ADA, term)


def test_groups() -> None:
    """A visibility list hides concepts from callers outside it."""
    model, _, _, _ = setup()
    term = values.Concept(
        path="glossary/bonus",
        kind="Reference",
        extensions={access.VISIBILITY: ["hr", "board"]},
    )
    assert not model.visible(ADA, term)
    assert model.visible(values.Principal(name="ana", groups=("board",)), term)
    single = values.Concept(
        path="glossary/one",
        kind="Reference",
        extensions={access.VISIBILITY: "finance"},
    )
    assert model.visible(ADA, single)
    blanks: tuple[object, ...] = ([], "", None, {"hr": True})
    for empty in blanks:
        unlisted = values.Concept(
            path="glossary/open",
            kind="Reference",
            extensions={access.VISIBILITY: empty},
        )
        assert model.visible(BEN, unlisted), empty
    restricted = values.Concept(
        path="bigquery/orders",
        kind="BigQuery Table",
        binding=fakes.binding(fakes.ORDERS),
        extensions={access.VISIBILITY: ["hr"]},
    )
    assert not model.visible(ADA, restricted)
