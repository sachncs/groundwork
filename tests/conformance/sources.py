# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Source must honour.

Each implementation's tests call verify with a subject built on a fake
platform client, so the contract runs without a cloud project.
"""

import pytest

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values


def verify(
    subject: seams.Source, credentials: object, writes: list[str]
) -> None:
    """Asserts that a source honours the Source contract.

    Args:
        subject: The source under test.
        credentials: Caller credentials the fake platform accepts.
        writes: Statements that would write; each must be refused.
    """
    assert isinstance(subject, seams.Source)
    assert isinstance(subject.name, str) and subject.name
    first = list(subject.survey())
    second = list(subject.survey())
    assert first == second, "survey must be deterministic"
    for asset in first:
        assert asset.source == subject.name
        assert subject.fingerprint(asset) == subject.fingerprint(asset)
        assert isinstance(subject.authorize(asset, credentials), bool)
    for statement in writes:
        with pytest.raises(errors.Breach):
            subject.query(statement, credentials, values.Limits())
