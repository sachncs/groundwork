# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Dictionary: definitions proposed when there is no query history.

A company that keeps no query history still documents its data. A
column described as "1 = active, 0 = inactive" defines the subsets
"active customers" and "inactive customers"; a column named like a
flag that holds only 0 and 1 defines the rows where it is set; and
every declared or proven key defines a path between two tables.
propose turns each into a Finding, from the surveyed assets, their
descriptions, a profile of the data and the joins the build found,
with no model and no past query.

A profile checks what the dictionary says: the documented codes are
checked against the values the column holds, and the finding notes
whether they match. A flag is proposed only when the profile shows
the column holds exactly its two values. Sensitive columns, key
columns and restricted assets are never profiled and never proposed.

Typical use:

    >>> from groundwork.build import dictionary
    >>> dictionary.codes("Values: 1 = active, 0 = inactive")
    (('1', 'active'), ('0', 'inactive'))
    >>> dictionary.subject("is_member")
    'member'
"""

import collections
import itertools
import re
from collections.abc import Mapping, Sequence

from sqlglot import exp

from groundwork.build import discovery
from groundwork.build import joins
from groundwork.build import units
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values

YES = frozenset({"yes", "true", "y", "t"})
NO = frozenset({"no", "false", "n", "f"})
MARKS = frozenset({"is", "has", "flag"})
LABEL = 4
CHAINS = 40
NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
SEGMENTS = re.compile(r"[,;\n]|\.\s")
CODE = re.compile(
    r"(?:^|(?<=[\s(]))"
    r"(?P<code>'[^']*'|\"[^\"]*\"|-?\d+(?:\.\d+)?|[A-Za-z0-9]{1,3})"
    r"\s*(?:=|:|->|means|stands\s+for)\s*"
    r"(?P<label>[A-Za-z][A-Za-z0-9 '/-]*?)\s*\)?\s*$",
    re.IGNORECASE,
)
WORDS = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
PROBES = {
    "integer": (("0", "1"),),
    "boolean": (("0", "1"), ("false", "true")),
    "string": (("N", "Y"), ("false", "true"), ("no", "yes")),
}
NOTES = {
    "confirmed": "A profile of the data found exactly these codes.",
    "differs": (
        "A profile of the data found values the dictionary does not"
        " list, or missed some it does."
    ),
    "unchecked": "The data could not be profiled to confirm the codes.",
}


def codes(description: str) -> tuple[tuple[str, str], ...]:
    """Reads the coded values a column's description documents.

    Args:
        description: The description, such as "1 = active,
            0 = inactive" or "Values: Y: yes; N: no".

    Returns:
        Each code with its label, in the order documented; nothing
        unless at least two distinct codes are found, since one is
        more likely prose than a code list.
    """
    found: dict[str, str] = {}
    for segment in SEGMENTS.split(description):
        match = CODE.search(segment.strip())
        if match is None:
            continue
        label = " ".join(match.group("label").lower().split())
        code = match.group("code").strip("'\"")
        if code.lower() != "values" and len(label.split()) <= LABEL:
            found.setdefault(code, label)
    return tuple(found.items()) if len(found) > 1 else ()


def words(name: str) -> list[str]:
    """Splits a column or table name into lowercase words.

    Args:
        name: The name, in snake_case, camelCase or with spaces.

    Returns:
        Its words, in order.
    """
    return [word.lower() for word in WORDS.findall(name)]


def subject(column: str) -> str:
    """Names what a flag column marks.

    Args:
        column: The column's name, such as "is_member".

    Returns:
        Its words without "is", "has" and "flag".
    """
    return " ".join(word for word in words(column) if word not in MARKS)


def noun(table: str) -> str:
    """Names a table for people.

    Args:
        table: The table's fully qualified name.

    Returns:
        The words of the last part of its name.
    """
    return " ".join(words(table.rsplit(".", 1)[-1]))


def flaglike(column: values.Column) -> bool:
    """Reports whether a column's name marks it as a flag.

    Args:
        column: The column.

    Returns:
        True when its name starts with "is" or "has", or ends with
        "flag", and names something besides.
    """
    split = words(column.name)
    marked = bool(split) and (split[0] in ("is", "has") or split[-1] == "flag")
    return marked and bool(subject(column.name))


def kind(column: values.Column) -> str:
    """Names the family of a column's type, for its literals.

    Args:
        column: The column.

    Returns:
        "boolean" for a boolean type; otherwise its join family,
        such as "integer" or "string".
    """
    if column.kind.upper().startswith("BOOL"):
        return "boolean"
    return joins.family(column.kind)


def literal(column: values.Column, code: str) -> exp.Expr:
    """Writes a code as the literal a column compares with.

    Args:
        column: The column.
        code: The code, as documented.

    Returns:
        A number for a numeric column and a numeric code, a boolean
        for a boolean column and a "true" or "false" code, and a
        string otherwise.
    """
    family = kind(column)
    if family == "boolean" and code.lower() in ("true", "false"):
        return exp.Boolean(this=code.lower() == "true")
    numeric = family in ("integer", "decimal", "float", "boolean")
    if numeric and NUMBER.fullmatch(code):
        return exp.Literal.number(code)
    return exp.Literal.string(code)


def subset(
    asset: values.Asset,
    column: values.Column,
    code: str,
    catalog: Mapping[str, Sequence[str]],
    dialect: str,
) -> units.Unit | None:
    """Writes the subset of rows where a column holds one code.

    The SQL is lifted out the way a past query's would be, so the
    same subset found in history is the same unit.

    Args:
        asset: The table.
        column: The column.
        code: The code.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect.

    Returns:
        The subset, or None when its SQL does not trace.
    """
    predicate = exp.EQ(
        this=units.spell(f"{asset.name}.{column.name}"),
        expression=literal(column, code),
    )
    query = exp.select("*").from_(units.refer(asset.name)).where(predicate)
    try:
        found = units.extract(query.sql(dialect=dialect), catalog, dialect)
    except errors.Invalid:
        return None
    return next((unit for unit in found if unit.kind == "subset"), None)


def check(
    source: seams.Source,
    asset: values.Asset,
    column: values.Column,
    listed: Sequence[str],
) -> str:
    """Asks a profile whether a column holds exactly the listed values.

    Args:
        source: The source that holds the asset.
        asset: The table.
        column: The column.
        listed: The values, as text.

    Returns:
        "confirmed" when it holds exactly them, "differs" when it
        does not, and "unchecked" when the profile failed.
    """
    claim = values.Claim("values", column.name, tuple(sorted(listed)))
    try:
        profile = source.profile(asset, [claim])
    except errors.Error:
        return "unchecked"
    return "differs" if profile.broken else "confirmed"


def coded(
    source: seams.Source,
    asset: values.Asset,
    column: values.Column,
    catalog: Mapping[str, Sequence[str]],
    dialect: str,
) -> list[discovery.Finding]:
    """Proposes a subset for each code a column's description lists.

    Args:
        source: The source that holds the asset.
        asset: The table.
        column: The column.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect.

    Returns:
        One finding per documented code, named by its label and the
        table, with what the profile showed; none when the column
        documents no codes.
    """
    pairs = codes(column.description)
    if not pairs:
        return []
    note = NOTES[check(source, asset, column, [code for code, _ in pairs])]
    found = []
    for code, label in pairs:
        unit = subset(asset, column, code, catalog, dialect)
        if unit is None:
            continue
        what = label
        if label in YES:
            what = subject(column.name)
        elif label in NO:
            what = f"not {subject(column.name)}"
        named = f"{what} {noun(asset.name)}"
        tags = (label, " ".join(words(column.name)), noun(asset.name))
        found.append(
            discovery.Finding(
                unit=unit,
                phrases=tuple(dict.fromkeys((named, *tags))),
                terms=(named,),
                origin=discovery.DICTIONARY,
                note=note,
            )
        )
    return found


def flagged(
    source: seams.Source,
    asset: values.Asset,
    column: values.Column,
    catalog: Mapping[str, Sequence[str]],
    dialect: str,
) -> list[discovery.Finding]:
    """Proposes the rows a flag column marks, when the data agrees.

    Args:
        source: The source that holds the asset.
        asset: The table.
        column: The column.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect.

    Returns:
        One finding for the rows where the flag is set, when the
        column is named like a flag and a profile shows it holds
        exactly a false and a true value; otherwise none.
    """
    if not flaglike(column):
        return []
    for unset, marked in PROBES.get(kind(column), ()):
        if check(source, asset, column, (unset, marked)) != "confirmed":
            continue
        unit = subset(asset, column, marked, catalog, dialect)
        if unit is None:
            return []
        named = f"{subject(column.name)} {noun(asset.name)}"
        return [
            discovery.Finding(
                unit=unit,
                phrases=(named, subject(column.name), noun(asset.name)),
                terms=(named,),
                origin=discovery.DICTIONARY,
                note=(
                    "A profile of the data found only the values"
                    f" {unset} and {marked}."
                ),
            )
        ]
    return []


def chains(
    joined: Sequence[tuple[str, joins.Join]],
    restricted: set[str],
) -> list[list[tuple[str, str, list[tuple[str, str]]]]]:
    """Lists the join paths of one and two steps the keys allow.

    Args:
        joined: Each accepted join, with the child asset it is from.
        restricted: The names of restricted assets, never joined.

    Returns:
        Each path as its steps; a step is the child, the parent and
        the pairs of columns the key equates, a key of several
        columns in one step. Paths of two steps come after all the
        single steps, at most forty of them.
    """
    steps: dict[tuple[str, str], list[tuple[str, str]]] = (
        collections.defaultdict(list)
    )
    for child, join in joined:
        if child == join.target or {child, join.target} & restricted:
            continue
        steps[(child, join.target)].append(
            (f"{child}.{join.column}", f"{join.target}.{join.field}")
        )
    single = [
        [(child, parent, pairs)] for (child, parent), pairs in steps.items()
    ]
    double = [
        [first[0], second[0]]
        for first, second in itertools.product(single, single)
        if first[0][1] == second[0][0]
        and second[0][1] not in (first[0][0], first[0][1])
    ]
    return single + double[:CHAINS]


def paths(
    joined: Sequence[tuple[str, joins.Join]],
    assets: Sequence[values.Asset],
    catalog: Mapping[str, Sequence[str]],
    dialect: str,
) -> list[discovery.Finding]:
    """Proposes a path for each chain of accepted joins.

    Args:
        joined: Each accepted join, with the child asset it is from.
        assets: The source's assets.
        catalog: The column names of each table, by its name.
        dialect: The SQL dialect.

    Returns:
        One finding per path whose SQL traces, named by its tables
        and noting whether every key was declared.
    """
    restricted = {asset.name for asset in assets if asset.restricted}
    declared = {
        f"{child}.{join.column}"
        for child, join in joined
        if join.origin == "declared"
    }
    found = []
    for chain in chains(joined, restricted):
        query = exp.select("*").from_(units.refer(chain[0][0]))
        for _, parent, pairs in chain:
            query = query.join(units.refer(parent), on=units.condition(pairs))
        try:
            lifted = units.extract(
                query.sql(dialect=dialect), catalog, dialect
            )
        except errors.Invalid:
            continue
        stated = all(
            left in declared for _, _, pairs in chain for left, _ in pairs
        )
        note = (
            "Joined by keys the source declares."
            if stated
            else "Joined by keys the data proved."
        )
        found += [
            discovery.Finding(
                unit=unit,
                phrases=tuple(
                    dict.fromkeys(
                        (
                            discovery.label(unit),
                            *(noun(table) for table in unit.tables),
                        )
                    )
                ),
                origin=discovery.DICTIONARY,
                note=note,
            )
            for unit in lifted
            if unit.kind == "path"
        ]
    return found


def propose(
    source: seams.Source,
    assets: Sequence[values.Asset],
    joined: Sequence[tuple[str, joins.Join]],
    dialect: str,
) -> tuple[discovery.Finding, ...]:
    """Proposes definitions from the dictionary, profiles and keys.

    Args:
        source: The source the assets belong to, whose profile
            checks the data.
        assets: Its assets, with the columns the packs' rules mark
            sensitive.
        joined: Each join the build accepted, with the child asset
            it is from.
        dialect: The SQL dialect of the source.

    Returns:
        The subsets each documented code or proven flag defines,
        then the paths the keys define.
    """
    catalog = {
        asset.name: [column.name for column in asset.columns]
        for asset in assets
    }
    found: list[discovery.Finding] = []
    for asset in assets:
        if asset.restricted:
            continue
        for column in asset.columns:
            if column.sensitive or column.key:
                continue
            found += coded(source, asset, column, catalog, dialect) or (
                flagged(source, asset, column, catalog, dialect)
            )
    found += paths(joined, assets, catalog, dialect)
    return tuple(found)
