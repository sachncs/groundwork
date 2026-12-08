# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: a pack's evaluation files name only what the code runs."""

import pathlib
import shutil
import tempfile

import pytest

from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.evaluation import suites
from groundwork.evaluation.mutations import attester
from groundwork.evaluation.mutations import description
from groundwork.evaluation.mutations import join
from groundwork.evaluation.mutations import scale
from groundwork.evaluation.mutations import visibility
from groundwork.packs import pack

PACKS = pathlib.Path(__file__).resolve().parents[2] / "packs"
AVAILABLE = suites.Suite(
    judges=tuple(wiring.judges()),
    adversaries=tuple(wiring.ADVERSARIES),
    mutations=tuple(
        made.name
        for made in (
            attester.Attester(),
            description.Description(),
            join.Join(),
            scale.Scale(),
            visibility.Visibility(),
        )
    ),
)


def test_finance() -> None:
    """The finance pack names real judges and realized probes."""
    found = suites.select(pack.Pack.load(PACKS / "finance"), AVAILABLE)
    assert found == suites.Suite(
        judges=(
            "number",
            "attestation",
            "grounding",
            "refusal",
            "extraction",
            "schema",
        ),
        adversaries=("absence", "injection"),
        mutations=("scale",),
    )


def test_retail() -> None:
    """The retail pack names real judges; its probes are words only."""
    found = suites.select(pack.Pack.load(PACKS / "retail"), AVAILABLE)
    assert found == suites.Suite(judges=("number", "attestation"))


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("judges", "judges:\n  - {name: numeric}\n"),
        ("adversaries", "adversaries:\n  - {name: periods, by: future}\n"),
        ("mutations", "mutations:\n  - {name: rescale, by: [scale]}\n"),
    ],
)
def test_unknown(name: str, text: str) -> None:
    """An unknown judge, adversary or mutation name raises Invalid.

    Args:
        name: The evaluation file to break.
        text: Its broken text.
    """
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder) / "finance"
        shutil.copytree(PACKS / "finance", root)
        (root / "evaluation" / f"{name}.yaml").write_text(text, "utf-8")
        loaded = pack.Pack.load(root)
    with pytest.raises(errors.Invalid, match="unknown name"):
        suites.select(loaded, AVAILABLE)


def test_once() -> None:
    """A code piece several entries name is selected once."""
    entries = [
        {"name": "periods", "by": "absence"},
        {"name": "units"},
        {"name": "lookalikes", "by": "absence"},
    ]
    picked = suites.pick(entries, {"absence"}, "adversaries.yaml", "by")
    assert picked == ("absence",)
