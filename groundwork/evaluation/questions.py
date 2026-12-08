# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Questions: people's verified questions, read from YAML.

The gold pool holds questions people wrote and checked, such as those
in questions/real.yaml. Their gold comes from an authority, the
people who verified it, so they gate like constructed questions. The
file holds one key, questions, listing entries whose keys are each
one word. Unknown keys are errors, so a typo can never weaken a gate.

    questions:
      - name: revenue
        text: What was revenue in FY2024?
        family: needle
        judge: number
        gold: {kind: number, value: 1200, tolerance: 0.5}
        expect: answered          # the default
        identity: restricted      # optional
        tags: [critical]          # optional
        split: holdout            # the default

For example:

    >>> from groundwork.evaluation import questions
    >>> found = questions.parse('''
    ... questions:
    ...   - {name: q, text: "?", family: needle, judge: number,
    ...      gold: {kind: number, value: 7}}
    ... ''')
    >>> found[0].gold.oracle, found[0].split.value
    ('authority', 'holdout')
"""

import enum
import pathlib
from collections.abc import Mapping, Sequence

import yaml

from groundwork.core import errors
from groundwork.core import values

ORACLE = "authority"
KEYS = frozenset(
    {
        "name",
        "text",
        "family",
        "judge",
        "gold",
        "expect",
        "identity",
        "tags",
        "split",
    }
)
REQUIRED = ("name", "text", "family", "judge", "gold")
GOLD = frozenset({"kind", "value", "tolerance"})
KINDS = frozenset({"rows", "number", "set", "ranking", "outcome"})


def fields(
    node: object, where: str, allowed: frozenset[str]
) -> Mapping[str, object]:
    """Reads a mapping whose keys must all be known.

    Args:
        node: The parsed YAML node.
        where: What the node is, for messages.
        allowed: The keys it may hold.

    Returns:
        The mapping.

    Raises:
        groundwork.core.errors.Invalid: The node is not a mapping or
            holds an unknown key.
    """
    if not isinstance(node, Mapping):
        raise errors.Invalid(f"{where} must be a mapping")
    unknown = sorted(str(key) for key in node if key not in allowed)
    if unknown:
        raise errors.Invalid(f"unknown keys in {where}: {unknown}")
    return node


def text(node: object, where: str) -> str:
    """Reads a piece of text that may not be empty.

    Args:
        node: The parsed YAML node.
        where: What the node is, for messages.

    Returns:
        The text.

    Raises:
        groundwork.core.errors.Invalid: The node is not text, or is
            empty.
    """
    if not isinstance(node, str) or not node.strip():
        raise errors.Invalid(f"{where} must be text")
    return node


def choice(kind: type[enum.Enum], node: object, where: str) -> str:
    """Reads one of an enumeration's values.

    Args:
        kind: The enumeration, such as values.Split.
        node: The parsed YAML node.
        where: What the node is, for messages.

    Returns:
        The value, which names a member of the enumeration.

    Raises:
        groundwork.core.errors.Invalid: The node is not one of the
            enumeration's values.
    """
    allowed = sorted(str(member.value) for member in kind)
    if not isinstance(node, str) or node not in allowed:
        raise errors.Invalid(f"{where} must be one of {allowed}")
    return node


def gold(node: object, where: str) -> values.Gold:
    """Reads a question's gold, which people verified.

    Args:
        node: The parsed gold mapping.
        where: What the node is, for messages.

    Returns:
        The gold, with the authority oracle.

    Raises:
        groundwork.core.errors.Invalid: A key is unknown or missing,
            the kind is unknown, or the tolerance is not a number of
            at least zero.
    """
    found = fields(node, where, GOLD)
    kind = found.get("kind")
    if kind not in KINDS:
        raise errors.Invalid(f"{where}.kind must be one of {sorted(KINDS)}")
    if "value" not in found:
        raise errors.Invalid(f"{where}.value is required")
    tolerance = found.get("tolerance", 0.0)
    if (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or tolerance < 0
    ):
        raise errors.Invalid(f"{where}.tolerance must be a number >= 0")
    return values.Gold(
        kind=str(kind),
        value=found["value"],
        tolerance=float(tolerance),
        oracle=ORACLE,
    )


def tags(node: object, where: str) -> tuple[str, ...]:
    """Reads a question's tags.

    Args:
        node: The parsed YAML node, or None for no tags.
        where: What the node is, for messages.

    Returns:
        The tags.

    Raises:
        groundwork.core.errors.Invalid: The node is not a list of
            text.
    """
    if node is None:
        return ()
    if not isinstance(node, list) or not all(
        isinstance(tag, str) for tag in node
    ):
        raise errors.Invalid(f"{where} must be a list of text")
    return tuple(node)


def question(node: object, index: int) -> values.Question:
    """Reads one question entry.

    Args:
        node: The parsed entry.
        index: Its position in the file, for messages.

    Returns:
        The question, which gates.

    Raises:
        groundwork.core.errors.Invalid: A key is unknown or missing, or
            a value is invalid.
    """
    where = f"questions[{index}]"
    found = fields(node, where, KEYS)
    missing = [key for key in REQUIRED if key not in found]
    if missing:
        raise errors.Invalid(f"{where} lacks {missing}")
    identity = found.get("identity")
    return values.Question(
        name=text(found["name"], f"{where}.name"),
        text=text(found["text"], f"{where}.text"),
        family=text(found["family"], f"{where}.family"),
        judge=text(found["judge"], f"{where}.judge"),
        gold=gold(found["gold"], f"{where}.gold"),
        expect=values.Expectation(
            choice(
                values.Expectation,
                found.get("expect", values.Expectation.ANSWERED.value),
                f"{where}.expect",
            )
        ),
        split=values.Split(
            choice(
                values.Split,
                found.get("split", values.Split.HOLDOUT.value),
                f"{where}.split",
            )
        ),
        identity=(
            None if identity is None else text(identity, f"{where}.identity")
        ),
        tags=tags(found.get("tags"), f"{where}.tags"),
    )


def build(document: object) -> tuple[values.Question, ...]:
    """Builds the questions from a parsed YAML document.

    Args:
        document: The parsed file.

    Returns:
        The questions, in file order.

    Raises:
        groundwork.core.errors.Invalid: The document is not a single
            questions list, an entry is invalid, or a name repeats.
    """
    top = fields(document, "the questions file", frozenset({"questions"}))
    entries = top.get("questions")
    if not isinstance(entries, Sequence) or isinstance(entries, str):
        raise errors.Invalid("the questions file must list questions")
    found = tuple(
        question(entry, index) for index, entry in enumerate(entries)
    )
    names = [entry.name for entry in found]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise errors.Invalid(f"question names repeat: {repeated}")
    return found


def parse(source: str) -> tuple[values.Question, ...]:
    """Reads questions from YAML text.

    Args:
        source: The file's text.

    Returns:
        The questions, in file order.

    Raises:
        groundwork.core.errors.Invalid: The text is not YAML or not a
            valid questions file.
    """
    try:
        document = yaml.safe_load(source)
    except yaml.YAMLError as error:
        raise errors.Invalid(f"the questions are not YAML: {error}") from error
    return build(document)


def load(path: pathlib.Path) -> tuple[values.Question, ...]:
    """Reads a questions file, such as questions/real.yaml.

    Args:
        path: The file.

    Returns:
        The questions, in file order, each with authority gold.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read or is
            not a valid questions file.
    """
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as error:
        raise errors.Invalid(f"{path}: {error}") from error
    return parse(source)
