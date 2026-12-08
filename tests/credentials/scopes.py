# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the scopes every mode requests are read-only."""

from groundwork.credentials import scopes
from tests.conformance import credentials as contract


def test_readonly() -> None:
    """No write scope is ever requested."""
    assert not set(scopes.READONLY) & contract.WRITE
    assert len(set(scopes.READONLY)) == 3
    for scope in scopes.READONLY:
        assert scope.startswith("https://www.googleapis.com/auth/")
        assert scope.endswith((".readonly", ".read", ".read_only"))
