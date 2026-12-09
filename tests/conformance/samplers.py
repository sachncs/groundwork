# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Sampler must honour.

Each implementation's tests call verify with the assets its survey
returned, so the contract runs on the implementation's own fixture.
"""

from collections.abc import Sequence

from groundwork.core import seams
from groundwork.core import texts
from groundwork.core import values


def verify(
    subject: seams.Sampler, assets: Sequence[values.Asset], limit: int = 2
) -> None:
    """Asserts that a source honours the Sampler contract.

    Args:
        subject: The source under test.
        assets: Assets its survey returned, sensitive ones among them.
        limit: The most values asked for per column.
    """
    assert isinstance(subject, seams.Sampler)
    for asset in assets:
        first = {
            name: list(held)
            for name, held in subject.samples(asset, limit).items()
        }
        again = subject.samples(asset, limit)
        assert first == {
            name: list(held) for name, held in again.items()
        }, "must be stable"
        allowed = {
            column.name
            for column in asset.columns
            if not column.sensitive and texts.textual(column)
        }
        assert set(first) <= allowed, "only its own, unsensitive text"
        for held in first.values():
            assert len(held) <= limit, "at most limit values"
            assert held == sorted(set(held)), "distinct and sorted"
            assert all(isinstance(value, str) for value in held)
            assert all(len(value) <= texts.LONGEST for value in held)
        if asset.restricted:
            assert not first, "a restricted asset is never sampled"
