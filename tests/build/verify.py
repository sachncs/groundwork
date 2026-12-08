# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: recording a person's review, within limits."""

import datetime
import pathlib
import tempfile

import pytest

from groundwork.build import verify
from groundwork.bundle import bundle
from groundwork.bundle import trust
from groundwork.core import errors
from groundwork.core import values
from tests.build import fakes


def shelf(root: pathlib.Path, count: int = 2) -> bundle.Bundle:
    """Publishes some draft concepts into a temp bundle.

    Args:
        root: The bundle folder.
        count: How many concepts.

    Returns:
        The bundle, holding glossary/t0, glossary/t1 and so on.
    """
    store = bundle.Bundle(root)
    store.publish(
        values.Concept(
            path=f"glossary/t{number}",
            kind="Reference",
            generated=values.Event("groundwork/gemini-x", fakes.NOW),
            status=values.Status.DRAFT,
        )
        for number in range(count)
    )
    return store


def test_verify() -> None:
    """Each concept gains a human event and becomes stable."""
    with tempfile.TemporaryDirectory() as folder:
        store = shelf(pathlib.Path(folder))
        paths = ["glossary/t0", "glossary/t1", "glossary/t0"]
        done = verify.verify(store, paths, "ana.lee@acme.example", fakes.LATER)
        assert [concept.path for concept in done] == paths[:2]
        concept = store.read("glossary/t1")
        assert concept.verified == (
            values.Event("human:ana.lee@acme.example", fakes.LATER),
        )
        assert concept.status is values.Status.STABLE
        assert trust.tier(concept) is values.Tier.HUMAN
        log = (pathlib.Path(folder) / "log.md").read_text(encoding="utf-8")
        assert "Verified glossary/t0, glossary/t1" in log
        assert not verify.verify(store, [], "ana", fakes.LATER)


def test_limit() -> None:
    """More paths than the limit at once are refused."""
    with tempfile.TemporaryDirectory() as folder:
        store = shelf(pathlib.Path(folder), 21)
        paths = [f"glossary/t{number}" for number in range(21)]
        with pytest.raises(errors.Invalid, match="limit is 20"):
            verify.verify(store, paths, "ana", fakes.LATER)
        assert verify.verify(store, paths[:20], "ana", fakes.LATER)
        with pytest.raises(errors.Invalid, match="limit is 1"):
            verify.verify(store, paths[:2], "ana", fakes.LATER, limit=1)
        assert not store.read("glossary/t20").verified


def test_reviewer() -> None:
    """Only identifiers that look like a person may verify."""
    refused = (
        "",
        "human:ana",
        "ana lee",
        "renovate[bot]",
        "dependabot",
        "ci-runner",
        "release.bot@acme.example",
        "builder@acme.iam.gserviceaccount.com",
    )
    for reviewer in refused:
        assert not verify.person(reviewer), reviewer
    for reviewer in ("ana", "Ana.Lee", "ana_lee@acme.example"):
        assert verify.person(reviewer), reviewer
    with tempfile.TemporaryDirectory() as folder:
        store = shelf(pathlib.Path(folder))
        with pytest.raises(errors.Invalid, match="person"):
            verify.verify(store, ["glossary/t0"], "ci-bot", fakes.LATER)


def test_time() -> None:
    """Reviews need a timezone and must follow the generation."""
    with tempfile.TemporaryDirectory() as folder:
        store = shelf(pathlib.Path(folder))
        naive = datetime.datetime(2026, 12, 2)
        with pytest.raises(errors.Invalid, match="timezone"):
            verify.verify(store, ["glossary/t0"], "ana", naive)
        early = fakes.NOW - datetime.timedelta(days=1)
        with pytest.raises(errors.Invalid, match="generated after"):
            verify.verify(store, ["glossary/t0"], "ana", early)


def test_atomic() -> None:
    """A path that names no concept leaves every concept unchanged."""
    with tempfile.TemporaryDirectory() as folder:
        store = shelf(pathlib.Path(folder))
        before = store.file("glossary/t0").read_text(encoding="utf-8")
        with pytest.raises(errors.Invalid, match="no concept"):
            verify.verify(
                store, ["glossary/t0", "glossary/none"], "ana", fakes.LATER
            )
        after = store.file("glossary/t0").read_text(encoding="utf-8")
        assert after == before
