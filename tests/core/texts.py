# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: which columns hold text."""

from groundwork.core import texts
from groundwork.core import values


def test_textual() -> None:
    """Declared text types, and no type at all, may hold text."""
    assert texts.textual(values.Column("a", "VARCHAR(20)"))
    assert texts.textual(values.Column("a", "STRING"))
    assert texts.textual(values.Column("a", ""))
    assert not texts.textual(values.Column("a", "REAL"))
    assert not texts.textual(values.Column("a", "INT64"))
