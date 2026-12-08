# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: adding dated entries to log.md."""

import datetime

from groundwork.bundle import log

FIRST = datetime.date(2026, 11, 1)
SECOND = datetime.date(2026, 11, 15)
THIRD = datetime.date(2026, 12, 1)

LOG = """# Log

## 2026-12-01

- Third.

## 2026-11-01

- First.
"""


def test_new() -> None:
    """A new log gets a title and one dated section."""
    assert log.add("", "Hello.", FIRST) == (
        "# Log\n\n## 2026-11-01\n\n- Hello.\n"
    )


def test_same() -> None:
    """An entry joins the end of its date's section."""
    assert log.add(LOG, "Again.", THIRD) == LOG.replace(
        "- Third.\n", "- Third.\n- Again.\n"
    )
    assert log.add(LOG, "Again.", FIRST) == LOG + "- Again.\n"


def test_order() -> None:
    """New dates go before the first older date, newest first."""
    assert log.add(LOG, "Second.", SECOND) == LOG.replace(
        "## 2026-11-01", "## 2026-11-15\n\n- Second.\n\n## 2026-11-01"
    )
    newest = datetime.date(2027, 1, 1)
    assert log.add(LOG, "New.", newest) == LOG.replace(
        "## 2026-12-01", "## 2027-01-01\n\n- New.\n\n## 2026-12-01"
    )
    oldest = datetime.date(2026, 1, 1)
    assert log.add(LOG + "\n\n", "Old.", oldest) == (
        LOG + "\n## 2026-01-01\n\n- Old.\n"
    )


def test_bare() -> None:
    """A heading with no entries gets a blank line, then the entry."""
    text = "## 2026-12-01\n## 2026-11-01\n- First.\n"
    assert log.add(text, "Third.", THIRD) == (
        "## 2026-12-01\n\n- Third.\n\n## 2026-11-01\n- First.\n"
    )


def test_lines() -> None:
    """Later lines of an entry are indented under its bullet."""
    assert log.add("", "One.\nTwo.", FIRST).endswith("- One.\n  Two.\n")


def test_headings() -> None:
    """Level-two headings are found; deeper ones are not."""
    text = "# Log\n## 2026-12-01\n### Detail\n##  bad \n"
    assert log.headings(text) == [(1, "2026-12-01"), (3, "bad")]
    assert log.day("2026-12-01") == THIRD
    assert log.day("2026-13-01") is None
    assert log.day("Dec 1") is None
