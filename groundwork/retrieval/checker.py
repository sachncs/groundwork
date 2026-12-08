# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Checker: whether a candidate query compiles against the source.

Before a query is run, or shown as an answer, the checker asks the
source to compile it and nothing more: the statement is prefixed
with EXPLAIN, so the engine plans it without reading a row, through
the source's own read-only query path, with the credentials of
whoever asks. A query that does not compile
comes back with the engine's message and the columns or tables it
names that do not exist, so whoever wrote it can fix that name.

Typical use:

    checker = checker.Checker(source)
    outcome = checker.check("SELECT nme FROM customers")
    outcome.valid, outcome.unknown   # (False, ("nme",))

For example:

    >>> from groundwork.retrieval import checker
    >>> checker.unknown("no such column: T1.nme")
    ('T1.nme',)
"""

import dataclasses
import re

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values

PREFIX = "EXPLAIN "
MISSING = re.compile(
    r"(?:no such (?:column|table)|unrecognized name|not found):?\s*"
    r"[`\"']?([^\s`\"']+)",
    re.IGNORECASE,
)


@dataclasses.dataclass(frozen=True, slots=True)
class Outcome:
    """Whether one query compiles, and why not.

    Attributes:
        valid: True when the source compiled it.
        unknown: The column or table names it uses that do not
            exist, as the engine spells them.
        message: The engine's message when it did not compile.
    """

    valid: bool
    unknown: tuple[str, ...] = ()
    message: str = ""


def unknown(message: str) -> tuple[str, ...]:
    """Reads the unknown names an engine's message reports.

    Args:
        message: The engine's error message.

    Returns:
        Each name it says does not exist, in order, each once.
    """
    return tuple(dict.fromkeys(MISSING.findall(message)))


class Checker:
    """Compiles candidate queries against one source, reading no row.

    Attributes:
        source: The source, read-only.
        prefix: What turns a query into a plan request.
    """

    def __init__(self, source: seams.Source, prefix: str = PREFIX) -> None:
        """Binds the checker to a source.

        Args:
            source: The source.
            prefix: What turns a query into a plan request; EXPLAIN
                for SQLite.
        """
        self.source = source
        self.prefix = prefix

    def check(self, statement: str, credentials: object = None) -> Outcome:
        """Asks the source to compile one query.

        Args:
            statement: The query, one statement.
            credentials: The caller's credentials, which the source
                compiles it with; None for a source that needs none.

        Returns:
            The outcome. A statement the source refuses, as a write
            or for its size, is not valid either.
        """
        text = statement.strip().rstrip(";")
        if not text:
            return Outcome(False, (), "the query is empty")
        try:
            self.source.query(
                self.prefix + text, credentials, values.Limits(rows=1)
            )
        except errors.Error as failure:
            message = str(failure)
            return Outcome(False, unknown(message), message)
        return Outcome(True)
