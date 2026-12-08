# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Sketcher must honour.

Each implementation's tests call verify with the assets its survey
returned, so the contract runs on the implementation's own fixture.
"""

from collections.abc import Sequence

from groundwork.core import seams
from groundwork.core import values


def verify(subject: seams.Sketcher, assets: Sequence[values.Asset]) -> None:
    """Asserts that a source honours the Sketcher contract.

    Args:
        subject: The source under test.
        assets: Assets its survey returned, sensitive ones among them.
    """
    assert isinstance(subject, seams.Sketcher)
    for asset in assets:
        first = list(subject.sketch(asset))
        assert first == list(subject.sketch(asset)), "must be stable"
        names = [sketch.column for sketch in first]
        assert len(names) == len(set(names)), "one sketch per column"
        allowed = {
            column.name for column in asset.columns if not column.sensitive
        }
        assert set(names) <= allowed, "only its own, unsensitive columns"
        if asset.restricted:
            assert not first, "a restricted asset is never sketched"
