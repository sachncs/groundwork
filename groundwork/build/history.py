# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""History: recurring query shapes, stripped of their literals.

Query history holds other people's statements and the values they
filtered on, so nothing from it is used until every literal is gone.
normalize replaces string and number literals with "?" and drops
comments; candidates counts how often each normalized shape recurs,
the raw material for metrics.

Reading history is opt-in. candidates returns nothing unless the
caller enables it, and draft sends normalized shapes to a writer only
when the caller enables that too.

Typical use:

    >>> from groundwork.build import history
    >>> history.normalize(
    ...     "SELECT * FROM `p.d.t2` WHERE name = 'Ana' AND n > 42")
    'SELECT * FROM `p.d.t2` WHERE name = ? AND n > ?'
    >>> [(found.statement, found.count) for found in history.candidates(
    ...     ["SELECT 1", "SELECT 2", "SELECT x"], enabled=True)]
    [('SELECT ?', 2), ('SELECT x', 1)]
"""

import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence

from groundwork.core import seams

TOKENS = re.compile(
    r"""
    (?P<comment>--[^\n]*|\#[^\n]*|/\*.*?\*/)
    | (?P<name>`(?:[^`\\]|\\.)*`)
    | (?P<string>
        (?:[rRbB]{1,2})?
        (?:'''.*?'''|\"\"\".*?\"\"\"|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
      )
    | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<number>
        0[xX][0-9A-Fa-f]+
        | (?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?
      )
    """,
    re.VERBOSE | re.DOTALL,
)
LISTS = re.compile(r"\(\s*\?(?:\s*,\s*\?)+\s*\)")
PLACEHOLDER = "?"
SCHEMA: Mapping[str, object] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["name", "description"],
}


@dataclasses.dataclass(frozen=True, slots=True)
class Candidate:
    """One normalized statement and how often it recurs.

    Attributes:
        statement: The statement with every literal replaced.
        count: How many statements normalized to it.
    """

    statement: str
    count: int


def replace(match: re.Match[str]) -> str:
    """Rewrites one token of a statement.

    Args:
        match: The token, matched by TOKENS.

    Returns:
        A space for a comment, "?" for a literal, and the token
        itself otherwise.
    """
    if match.lastgroup == "comment":
        return " "
    if match.lastgroup in ("string", "number"):
        return PLACEHOLDER
    return match.group(0)


def normalize(sql: str) -> str:
    """Replaces every literal in a statement with a placeholder.

    String literals, in any quoting or prefix, and number literals
    become "?"; comments are dropped; a list of placeholders such as
    "(?, ?, ?)" collapses to "(?)"; whitespace collapses to single
    spaces. Quoted names and words that hold digits are kept.

    Args:
        sql: The statement.

    Returns:
        The normalized statement.
    """
    stripped = TOKENS.sub(replace, sql)
    collapsed = " ".join(stripped.split())
    return LISTS.sub("(?)", collapsed)


def candidates(
    statements: Iterable[str], enabled: bool = False, least: int = 1
) -> tuple[Candidate, ...]:
    """Counts the normalized statements by frequency.

    Args:
        statements: Statements read from query history.
        enabled: True when the configuration opts in to history.
        least: The fewest occurrences a candidate needs.

    Returns:
        The candidates, most frequent first, then by statement; none
        when history is not enabled.
    """
    if not enabled:
        return ()
    counts: dict[str, int] = {}
    for statement in statements:
        shape = normalize(statement)
        if shape:
            counts[shape] = counts.get(shape, 0) + 1
    ranked = sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))
    return tuple(
        Candidate(statement, count)
        for statement, count in ranked
        if count >= least
    )


def draft(
    found: Sequence[Candidate], writer: seams.Writer, enabled: bool = False
) -> tuple[tuple[Candidate, str], ...]:
    """Asks a writer to name and describe each candidate.

    Each statement is normalized again before it is sent, so a
    literal can never reach the writer.

    Args:
        found: The candidates.
        writer: The language model.
        enabled: True when the caller allows history to reach a
            model.

    Returns:
        Each candidate with the writer's JSON reply; nothing, and no
        call to the writer, when not enabled.
    """
    if not enabled:
        return ()
    return tuple(
        (
            candidate,
            writer.write(
                "Name and describe the metric this query computes.\n"
                + normalize(candidate.statement)
                + "\n",
                SCHEMA,
            ),
        )
        for candidate in found
    )
