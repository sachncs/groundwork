# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Codes: whether a statement sees the codes a redefinition moved.

When a column of few distinct values is redefined, its sketches tell
which codes still hold the same rows and which moved. A statement
that reads the column only by comparing it with kept values, as in
"status = 'paid'" or "status IN (1, 2)", gives every row the same
truth as before, so the redefinition does not reach it. Any other
reading may see the moved values: projecting, grouping, joining,
ordering or aggregating the column, comparing it with a moved or an
unknown value, by a range or a pattern, or reading it through a
star.

A literal is coded the way a sketch codes a value: the first twelve
hex digits of the SHA-256 of the value's Python form. A literal may
meet a column as text or as a number, so every form it can take is
coded, and it counts as kept only when no form moved and some form
is kept. A value the sketch never saw, or one coded another way, is
therefore never passed over.

Typical use:

    >>> from groundwork.core import lineage
    >>> from groundwork.watch import changes, codes
    >>> paid, due = codes.code("paid"), codes.code("due")
    >>> moved = changes.Recoding("status", (paid,), (due,))
    >>> sql = "SELECT id FROM orders WHERE status = 'paid'"
    >>> found = lineage.trace(sql, {"orders": ["id", "status"]}, "sqlite")
    >>> codes.sees(sql, "orders.status", moved, found, "sqlite")
    False
"""

import hashlib

from sqlglot import exp

from groundwork.core import errors
from groundwork.core import lineage
from groundwork.watch import changes

SHORT = 12
COMPARISONS = (exp.EQ, exp.NEQ)


def code(value: object) -> str:
    """Codes one value the way a sketch records it.

    Args:
        value: The value, as Python holds it.

    Returns:
        The first twelve hex digits of the SHA-256 of its form.
    """
    return hashlib.sha256(repr(value).encode()).hexdigest()[:SHORT]


def forms(literal: exp.Expr) -> list[object]:
    """Lists the values a literal can match a column as.

    Args:
        literal: A literal, or the negation of a number.

    Returns:
        Its text, and the integer and the float it reads as, when it
        reads as a number; none for any other expression.
    """
    negated = isinstance(literal, exp.Neg)
    node = literal.this if negated else literal
    if not isinstance(node, exp.Literal) or (negated and node.is_string):
        return []
    text = ("-" if negated else "") + str(node.this)
    found: list[object] = [text]
    try:
        number = float(text)
    except ValueError:
        return found
    found.append(number)
    if number.is_integer():
        found.append(int(number))
    return found


def kept(literal: exp.Expr, recoding: changes.Recoding) -> bool:
    """Reports whether a literal names a value whose rows stayed.

    Args:
        literal: The expression a column is compared with.
        recoding: How the column's codes moved.

    Returns:
        True when some form of it is a kept code and none moved.
    """
    found = {code(form) for form in forms(literal)}
    if found & set(recoding.moved):
        return False
    return bool(found & set(recoding.kept))


def steady(node: exp.Column, recoding: changes.Recoding) -> bool:
    """Reports whether a reference compares the column with kept values.

    Args:
        node: A reference to the column.
        recoding: How the column's codes moved.

    Returns:
        True when it is one side of an equality or inequality whose
        other side is a kept literal, or the subject of an IN whose
        every listed value is a kept literal.
    """
    parent = node.parent
    if isinstance(parent, COMPARISONS):
        other = parent.expression if parent.this is node else parent.this
        return kept(other, recoding)
    if isinstance(parent, exp.In) and parent.this is node:
        listed = parent.expressions
        if parent.args.get("query") is not None or not listed:
            return False
        return all(kept(value, recoding) for value in listed)
    return False


def sees(
    sql: str,
    column: str,
    recoding: changes.Recoding,
    found: lineage.Lineage,
    dialect: str,
) -> bool:
    """Reports whether a statement may see the codes that moved.

    Every reference to a column of the same name counts, whichever
    table it belongs to, so a reference that cannot be told apart
    is never passed over.

    Args:
        sql: The statement, which reads the column.
        column: The column, qualified by its table.
        recoding: How the column's codes moved.
        found: The statement's lineage.
        dialect: Its SQL dialect.

    Returns:
        False only when every reference compares the column with
        kept values and none joins, groups or orders by it, and no
        star but a count's reads it.
    """
    wanted = column.lower()
    roles = found.joined + found.grouped + found.ordered
    if any(read.lower() == wanted for read in roles):
        return True
    try:
        tree = lineage.parse(sql, dialect)
    except errors.Invalid:
        return True
    if any(
        not isinstance(star.parent, exp.Count)
        for star in tree.find_all(exp.Star)
    ):
        return True
    name = wanted.rsplit(".", 1)[-1]
    nodes = [
        node for node in tree.find_all(exp.Column) if node.name.lower() == name
    ]
    return not nodes or not all(steady(node, recoding) for node in nodes)
