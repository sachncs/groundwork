# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Hint: what a held-out question's hint names, as columns and formulas.

A held-out question may come with a hint: a line of prose that says
what a phrase refers to, which value stands for what, or how a figure
is computed. Evidence recovery scores retrieval against what the hint
states, so the scorer first has a Reader read it over the tables the
gold statement reads. The hint is split into clauses, and each clause
is read in four ways, keeping all that each finds:

* As formulas. The clause, each side of its stating words ("refers
  to", "means", "=" and the like), and every comparison or function
  call in it are traced by lineage. Arithmetic spelled as a word
  function, such as RATIO(a, b) or DIFF(a, b), is first rewritten,
  and an aggregate filtered inside, such as SUM(a WHERE b = 1), as
  an aggregate of a CASE. What traces yields its normalised
  predicates and derived expressions, every comparison inside them,
  and the columns it reads; a bare column yields only the column.
* As values. A value the gold statement compares a column with, by
  equality, IN or LIKE, yields that comparison when the clause
  quotes it, or names it as a whole word when it is long enough not
  to occur by chance.
* As names. A quoted, backticked or dotted name, or a word spelled
  like an identifier, yields the column or table of the gold
  statement's tables it names, ignoring case and separators.
* As words, only when nothing else in the clause yields anything. A
  column of the gold statement yields itself when each of the words
  of its name appears in the clause.

A hint none of whose clauses yields anything is unscored, with its
reason: "prose" when it states no formula and quotes no name, and
"unresolved" when what it names is no column of those tables.

For example:

    >>> from groundwork.core import lineage
    >>> from groundwork.evaluation.bridge import hint
    >>> catalog = {"orders": ["id", "state", "amount"]}
    >>> found = lineage.trace(
    ...     "SELECT SUM(amount) FROM orders WHERE state = 'D'",
    ...     catalog, "sqlite")
    >>> reader = hint.Reader(found, catalog, "sqlite")
    >>> sorted(reader.read("delivered refers to state = 'D'").marks)
    ["orders.state = 'd'"]
    >>> read = reader.read("total = RATIO(SUM(amount), COUNT(id))")
    >>> sorted(read.marks)
    ['sum(orders.amount) / count(orders.id)']
    >>> reader.read("Nothing to see here.").reason
    'prose'
"""

import dataclasses
import re
from collections.abc import Iterator, Mapping, Sequence

from sqlglot import exp

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.evaluation.bridge import gold
from groundwork.evaluation.bridge import novelty
from groundwork.sources import sqlite

PROSE = "prose"
UNRESOLVED = "unresolved"
CLAUSES = re.compile(r";|\n|\.\s|,\s+(?=[a-z][\w ]*\s(?:refers?|means?)\s)")
STATES = re.compile(
    r"\s+(?:refers?\s+to|means?|stands?\s+for|is\s+defined\s+as"
    r"|denotes|indicates|can\s+be\s+(?:\w+\s+)?(?:by|as)"
    r"|is\s+(?:computed|calculated)\s+(?:by|as))\s+",
    re.IGNORECASE,
)
EQUALS = re.compile(r"\s*=\s*")
CALL = re.compile(r"\b([a-z_]\w*)\s*\(", re.IGNORECASE)
WITHIN = re.compile(r"\s+(?:where|when)\s+", re.IGNORECASE)
WORDS = {
    "/": "ratio quotient div divide",
    "-": "difference diff minus subtract",
    "*": "product times mul multiply",
    "+": "plus add",
}
OPERATORS = {
    word: operator
    for operator, words in WORDS.items()
    for word in words.split()
}
OPERAND = r"(?:'[^']*'|\"[^\"]*\"|\w[\w.]*(?:\s*\([^()]*\))?)"
COMPARISON = re.compile(
    rf"{OPERAND}\s*(?:<>|!=|>=|<=|=|<|>)\s*{OPERAND}"
    rf"|{OPERAND}\s+(?:not\s+)?(?:like\s+{OPERAND}"
    rf"|between\s+{OPERAND}\s+and\s+{OPERAND}"
    rf"|in\s*\([^()]*\)|is\s+(?:not\s+)?null)",
    re.IGNORECASE,
)
QUOTED = re.compile(r"'([^']+)'|\"([^\"]+)\"")
DOTTED = re.compile(r"\b(\w+)\.(\w+)\b")
SHAPED = re.compile(r"_|[a-z][A-Z]|[A-Za-z]\d|\d[A-Za-z]")
ACRONYM = re.compile(r"^[A-Z]{2,}$")
TOKEN = re.compile(r"\b\w+\b")
SIGNS = re.compile(r"[=<>(`\"]|(?<!\w)'|'(?!\w)")
WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
COMPARISONS = (
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.Like,
    exp.In,
    exp.Between,
    exp.Is,
)
SHORT = 3


@dataclasses.dataclass(frozen=True, slots=True)
class Hint:
    """What one hint names, as the scorer compares it.

    Attributes:
        marks: The normalised predicates and derived expressions it
            states, and every comparison inside them.
        columns: The columns it names, as "<table>.<column>", or a
            table as "<table>.*".
        reason: Why it is unscored, "prose" or "unresolved"; "" when
            it names something.
    """

    marks: frozenset[str] = frozenset()
    columns: frozenset[str] = frozenset()
    reason: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class Value:
    """A value the gold statement compares one column with.

    Attributes:
        text: The value, without LIKE's wildcards.
        mark: The normalised comparison.
        column: The column, as "<table>.<column>".
    """

    text: str
    mark: str
    column: str

    def named(self, clause: str) -> bool:
        """Reports whether a clause names this value.

        Args:
            clause: One clause of a hint.

        Returns:
            True when the clause quotes the value, spells it exactly
            as a whole word just before stating words such as
            "stands for", or holds it as a whole word in any case and
            it is long enough not to occur by chance.
        """
        escaped = re.escape(self.text)
        if re.search(rf"['\"]{escaped}['\"]", clause, re.IGNORECASE):
            return True
        if re.search(rf"(?<!\w){escaped}{STATES.pattern}", clause):
            return True
        if len(self.text) < SHORT or (
            self.text.isdigit() and len(self.text) <= SHORT
        ):
            return False
        return bool(
            re.search(rf"(?<!\w){escaped}(?!\w)", clause, re.IGNORECASE)
        )


def squash(name: str) -> str:
    """Spells a name without case or separators.

    Args:
        name: A column, table or phrase.

    Returns:
        Its lowercase letters and digits.
    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def words(name: str) -> frozenset[str]:
    """Lists the words of a name or a clause, singular and lowercase.

    Args:
        name: A column name, such as "NickName", or prose.

    Returns:
        Its runs of letters, split at case changes, and of digits,
        each lowercased with one trailing "s" dropped from longer
        words.
    """
    found = set()
    for word in WORD.findall(name):
        lowered = word.lower()
        if len(lowered) > SHORT and lowered.endswith("s"):
            lowered = lowered[:-1]
        found.add(lowered)
    return frozenset(found)


def close(text: str, start: int) -> int:
    """Finds where a parenthesis opened just before a place closes.

    Args:
        text: The text.
        start: The place just after the opening parenthesis.

    Returns:
        The place just after its closing parenthesis, or -1 when it
        never closes.
    """
    depth = 1
    for place in range(start, len(text)):
        if text[place] == "(":
            depth += 1
        elif text[place] == ")":
            depth -= 1
            if not depth:
                return place + 1
    return -1


def arguments(text: str) -> list[str]:
    """Splits a call's arguments at the commas outside parentheses.

    Args:
        text: The text between the call's parentheses.

    Returns:
        Each argument, stripped.
    """
    found, depth, last = [], 0, 0
    for place, letter in enumerate(text):
        if letter == "(":
            depth += 1
        elif letter == ")":
            depth -= 1
        elif letter == "," and not depth:
            found.append(text[last:place].strip())
            last = place + 1
    found.append(text[last:].strip())
    return found


def calls(text: str) -> Iterator[tuple[int, int, int]]:
    """Finds the function calls not inside another call.

    Args:
        text: The text.

    Yields:
        Each call's start, the place just after its opening
        parenthesis, and the place just after its closing one.
    """
    place = 0
    while match := CALL.search(text, place):
        end = close(text, match.end())
        if end < 0:
            return
        yield match.start(), match.end(), end
        place = end


def rewrite(text: str) -> str:
    """Spells out word functions and filtered aggregates as SQL.

    Args:
        text: A hint.

    Returns:
        The hint with arithmetic word functions of two or more
        arguments (RATIO, DIFF, PRODUCT, PLUS and the other words
        in WORDS) written as arithmetic, and an aggregate of
        "a WHERE b" written as the aggregate of
        "CASE WHEN b THEN a END"; inner calls first.
    """
    for match in reversed(list(CALL.finditer(text))):
        end = close(text, match.end())
        if end < 0:
            continue
        name = match.group(1)
        parts = arguments(text[match.end() : end - 1])
        within = WITHIN.split(parts[0], maxsplit=1)
        if name.lower() in OPERATORS and len(parts) > 1:
            joiner = f" {OPERATORS[name.lower()]} "
            written = "(" + joiner.join(f"({part})" for part in parts) + ")"
        elif len(parts) == 1 and len(within) == 2:
            value, condition = within
            written = f"{name}(CASE WHEN {condition} THEN {value} END)"
        else:
            continue
        text = text[: match.start()] + written + text[end:]
    return text


def clean(text: str) -> str:
    """Writes a hint's formulas the way SQL spells them.

    Args:
        text: A hint.

    Returns:
        The hint with curly quotes made straight, backticked names
        double quoted, spaced operators such as "> =" closed up,
        percent signs after numbers and table aliases such as "T1."
        dropped, and word functions rewritten.
    """
    for curly, straight in (("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"')):
        text = text.replace(curly, straight)
    text = text.replace("`", '"')
    text = re.sub(r"([<>!])\s+=", r"\1=", text)
    text = re.sub(r"(\d)\s*%", r"\1", text)
    text = re.sub(r"\bT\d+\.", "", text)
    return rewrite(text)


def balance(clause: str) -> str:
    """Closes the parentheses a clause leaves open.

    Args:
        clause: One clause.

    Returns:
        The clause, stripped, with a closing parenthesis added for
        each one left open.
    """
    text = clause.strip()
    return text + ")" * max(text.count("(") - text.count(")"), 0)


def sides(clause: str) -> list[str]:
    """Splits a clause at its first stating words.

    Args:
        clause: One clause, such as "active refers to status = 1".

    Returns:
        What follows and what precedes the first stating words such
        as "refers to" or "means", or else the first equals sign;
        nothing when it has neither.
    """
    for pattern in (STATES, EQUALS):
        parts = pattern.split(clause, maxsplit=1)
        if len(parts) == 2:
            return [part.strip() for part in reversed(parts) if part.strip()]
    return []


def compares(part: exp.Expr) -> bool:
    """Reports whether a comparison filters, rather than joins.

    Args:
        part: A comparison node.

    Returns:
        True when it reads a column and does not only equate two
        columns.
    """
    if part.find(exp.Column) is None:
        return False
    return not (
        isinstance(part, exp.EQ)
        and isinstance(part.this, exp.Column)
        and isinstance(part.expression, exp.Column)
    )


def formulas(found: lineage.Lineage, dialect: str) -> frozenset[str]:
    """Lists what a statement computes, and the comparisons inside.

    Args:
        found: The statement's lineage.
        dialect: The SQL dialect it is written in.

    Returns:
        Its normalised derived expressions and predicates, as
        novelty signs them, except a bare column; and every
        comparison inside them that filters, normalised.
    """
    kept = set()
    for text in novelty.signature(found, dialect):
        parsed = novelty.node(text, dialect)
        if isinstance(parsed, exp.Column):
            continue
        kept.add(text)
        if parsed is None:
            continue
        kept.update(
            novelty.normalize(part.sql(dialect=dialect), dialect)
            for part in parsed.find_all(*COMPARISONS)
            if compares(part)
        )
    return frozenset(kept)


class Reader:
    """Reads hints over the tables one gold statement reads.

    Attributes:
        found: The gold statement's lineage.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect.
        names: Each column of the gold statement's tables, as
            "<table>.<column>", and each of those tables, as
            "<table>.*", by its squashed name.
        values: The values the gold statement compares a column
            with.
    """

    def __init__(
        self,
        found: lineage.Lineage,
        catalog: Mapping[str, Sequence[str]],
        dialect: str = sqlite.DIALECT,
    ) -> None:
        """Indexes the gold statement's columns and values.

        Args:
            found: The gold statement's lineage.
            catalog: The column names of each table, by its name.
            dialect: The SQL dialect.
        """
        self.found = found
        self.catalog = catalog
        self.dialect = dialect
        self.names: dict[str, list[str]] = {}
        for table in found.tables:
            self.names.setdefault(squash(table), []).append(
                f"{table}.{gold.EVERY}"
            )
            for column in catalog.get(table, ()):
                self.names.setdefault(squash(column), []).append(
                    f"{table}.{column}"
                )
        self.values = tuple(self.compared())

    def compared(self) -> Iterator[Value]:
        """Finds the values the gold statement compares columns with.

        Yields:
            Each string value an equality, IN or LIKE in a filter or
            an output compares one column with directly, outside any
            subquery.
        """
        spelled = {column.lower(): column for column in self.found.columns}
        for text in self.found.filters + self.found.outputs:
            parsed = novelty.node(text, self.dialect)
            if parsed is None:
                continue
            for part in parsed.find_all(exp.EQ, exp.In, exp.Like):
                operands = [part.this, part.expression, *part.expressions]
                literals = [
                    operand.this.strip("%").strip()
                    for operand in operands
                    if isinstance(operand, exp.Literal) and operand.is_string
                ]
                column = part.find(exp.Column)
                if column is None or part.find(exp.Select) is not None:
                    continue
                name = f"{column.table}.{column.name}".lower()
                mark = novelty.normalize(
                    part.sql(dialect=self.dialect), self.dialect
                )
                for value in literals:
                    if value and name in spelled:
                        yield Value(value, mark, spelled[name])

    def read(self, text: str) -> Hint:
        """Reads one hint.

        Args:
            text: The hint.

        Returns:
            What its clauses name; unscored, with the reason, when
            they name nothing.
        """
        marks: set[str] = set()
        columns: set[str] = set()
        for clause in CLAUSES.split(clean(text)):
            found, named = self.clause(balance(clause))
            marks |= found
            columns |= named
        if marks or columns:
            return Hint(frozenset(marks), frozenset(columns))
        signed = SIGNS.search(text) or SHAPED.search(text)
        return Hint(reason=UNRESOLVED if signed else PROSE)

    def clause(self, text: str) -> tuple[set[str], set[str]]:
        """Reads one clause as formulas, values, names and words.

        Args:
            text: The clause.

        Returns:
            The marks and the columns it names.
        """
        marks: set[str] = set()
        columns: set[str] = set()
        for found in self.formula(text):
            marks |= formulas(found, self.dialect)
            columns.update(found.columns)
        for value in self.values:
            if value.named(text):
                marks.add(value.mark)
                columns.add(value.column)
        columns |= self.named(text)
        if not marks and not columns:
            columns = self.worded(text)
        return marks, columns

    def formula(self, text: str) -> list[lineage.Lineage]:
        """Traces a clause, its sides or else the formulas in it.

        Args:
            text: The clause.

        Returns:
            The lineage of the whole clause when it traces; else of
            each side of its stating words that traces, and of every
            comparison and call in it when no side computes anything.
        """
        whole = self.trace(text)
        if whole is not None:
            return [whole]
        found = [
            traced
            for traced in map(self.trace, sides(text))
            if traced is not None
        ]
        if not any(formulas(traced, self.dialect) for traced in found):
            found += self.spans(text)
        return found

    def spans(self, text: str) -> list[lineage.Lineage]:
        """Traces every comparison and outermost call in some text.

        A call that does not trace is searched again inside.

        Args:
            text: The text.

        Returns:
            The lineage of each that traces.
        """
        found = []
        for match in COMPARISON.finditer(text):
            traced = self.trace(match.group())
            if traced is not None:
                found.append(traced)
        for start, opened, end in calls(text):
            traced = self.trace(text[start:end])
            if traced is not None:
                found.append(traced)
            else:
                found += self.spans(text[opened : end - 1])
        return found

    def trace(self, piece: str) -> lineage.Lineage | None:
        """Traces one text as a predicate, else as an expression.

        The text is read over all the gold tables together first,
        then over each table alone.

        Args:
            piece: The text.

        Returns:
            Its lineage when it traces and reads a column; else None.
        """
        tables = self.found.tables
        groups = [tuple(tables)]
        if len(tables) > 1:
            groups += [(table,) for table in tables]
        for group in groups:
            named = ", ".join(sqlite.quote(name) for name in group)
            for sql in (
                f"SELECT 1 FROM {named} WHERE {piece}",
                f"SELECT {piece} FROM {named}",
            ):
                try:
                    found = lineage.trace(sql, self.catalog, self.dialect)
                except errors.Invalid:
                    continue
                return found if found.columns else None
        return None

    def named(self, text: str) -> set[str]:
        """Finds the columns and tables a clause names by name.

        Args:
            text: The clause.

        Returns:
            What each quoted or dotted name, each side of its stating
            words, and each word spelled like an identifier or an
            acronym, names among the gold statement's tables,
            preferring the columns the statement reads.
        """
        candidates = [
            first or second for first, second in QUOTED.findall(text)
        ]
        candidates += sides(text)
        candidates += [
            token
            for token in TOKEN.findall(text)
            if SHAPED.search(token) or ACRONYM.match(token)
        ]
        found = set()
        for candidate in candidates:
            found |= self.resolve(squash(candidate))
        for table, column in DOTTED.findall(text):
            found |= {
                name
                for name in self.resolve(squash(column))
                if squash(name.rsplit(".", 1)[0]) == squash(table)
            }
        return found

    def resolve(self, squashed: str) -> set[str]:
        """Looks up a squashed name among the gold tables.

        Args:
            squashed: The squashed name.

        Returns:
            The columns or tables it names, only those the gold
            statement reads when any is; nothing for an empty name.
        """
        matches = self.names.get(squashed, []) if squashed else []
        read = [name for name in matches if name in self.found.columns]
        return set(read or matches)

    def worded(self, text: str) -> set[str]:
        """Finds the gold columns whose name's words a clause holds.

        Args:
            text: The clause.

        Returns:
            Each column the gold statement reads, with a squashed
            name of at least SHORT letters, whose words all appear in
            the clause.
        """
        held = words(text)
        return {
            column
            for column in self.found.columns
            if len(squash(column.rsplit(".", 1)[1])) >= SHORT
            and words(column.rsplit(".", 1)[1]) <= held
        }
