# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: literal-stripped query history, counted and opt-in."""

import json

from groundwork.build import history
from tests.build import fakes


def test_strings() -> None:
    """Every kind of string literal becomes a placeholder."""
    cases = {
        "WHERE a = 'Ana'": "WHERE a = ?",
        "WHERE a = 'O\\'Brien'": "WHERE a = ?",
        'WHERE a = "Ana"': "WHERE a = ?",
        "WHERE a = r'\\d+' OR b = b'\\x00'": "WHERE a = ? OR b = ?",
        "WHERE a = '''multi\nline'''": "WHERE a = ?",
        'WHERE a = """x"""': "WHERE a = ?",
        "WHERE d = DATE '2026-12-01'": "WHERE d = DATE ?",
    }
    for sql, expected in cases.items():
        assert history.normalize(sql) == expected


def test_numbers() -> None:
    """Numbers become placeholders; names that hold digits stay."""
    cases = {
        "WHERE n > 42": "WHERE n > ?",
        "WHERE n > -3.5e10": "WHERE n > -?",
        "WHERE n IN (1, 2, 3)": "WHERE n IN (?)",
        "WHERE n = 0x1F AND m = .5": "WHERE n = ? AND m = ?",
        "SELECT t2.col1 FROM `p.d.t2` AS t2": (
            "SELECT t2.col1 FROM `p.d.t2` AS t2"
        ),
    }
    for sql, expected in cases.items():
        assert history.normalize(sql) == expected


def test_comments() -> None:
    """Comments, which may quote values, are dropped."""
    sql = "SELECT 1 -- for ana@acme\n# id 7\n/* 'x' */ FROM t"
    assert history.normalize(sql) == "SELECT ? FROM t"


def test_candidates() -> None:
    """Normalized statements are counted only when opted in."""
    statements = [
        "SELECT * FROM t WHERE id = 1",
        "SELECT * FROM t WHERE id = 2",
        "SELECT * FROM t WHERE id = 'x'",
        "SELECT a FROM u",
        "  ",
    ]
    assert not history.candidates(statements)
    found = history.candidates(statements, enabled=True)
    assert found == (
        history.Candidate("SELECT * FROM t WHERE id = ?", 3),
        history.Candidate("SELECT a FROM u", 1),
    )
    assert history.candidates(statements, enabled=True, least=2) == found[:1]


def test_draft() -> None:
    """Nothing reaches a writer unless the caller enables it."""
    scribe = fakes.Scribe()
    found = (history.Candidate("SELECT * FROM t WHERE name = 'Ana'", 2),)
    assert not history.draft(found, scribe)
    assert not scribe.prompts
    drafted = history.draft(found, scribe, enabled=True)
    assert drafted[0][0] == found[0]
    assert json.loads(drafted[0][1])["description"]
    assert "Ana" not in scribe.prompts[0]
    assert "WHERE name = ?" in scribe.prompts[0]
    assert scribe.schemas == [history.SCHEMA]
