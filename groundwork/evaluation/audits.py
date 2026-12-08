# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Audits: the two checks dual gold must pass before it gates.

Dual gold is two independently written solvers agreeing, and
agreement alone never gates. A family whose questions use it gates
only when both checks pass:

* relations: the family's metamorphic relations hold on the gold
  values. Each dual question's gold carries the related quantities
  the relations read; every question must let at least one relation
  be evaluated and break none.
* passed: a person audited a sample of the family's questions and
  recorded that it passed, in the file evaluation.audits names.

The file holds one key, families, listing one entry per family:

    families:
      - name: retail
        auditor: ana@example.com
        date: 2026-11-30
        sample: 25
        passed: true

Every key is required and none other is allowed, so a typo can never
pass an audit. audit combines both checks into the report's audits.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation import audits
    >>> records = audits.parse('''
    ... families:
    ...   - {name: aggregate, auditor: ana@example.com,
    ...      date: 2026-11-30, sample: 20, passed: true}
    ... ''')
    >>> question = values.Question(
    ...     name="q", text="?", family="aggregate", judge="number",
    ...     gold=values.Gold(kind="number", value=3, oracle="dual",
    ...                      terms={"total": 3, "a": 1, "b": 2}))
    >>> audits.audit([question], records)["aggregate"]
    Audit(relations=True, passed=True)
"""

import dataclasses
import datetime
import pathlib
import re
from collections.abc import Mapping, Sequence

import yaml

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation import report
from groundwork.evaluation.families import metamorphic

DUAL = "dual"
KEYS = frozenset({"name", "auditor", "date", "sample", "passed"})
WORD = re.compile(r"^[a-z]+$")


@dataclasses.dataclass(frozen=True, slots=True)
class Record:
    """One audit a person recorded for one family's dual gold.

    Attributes:
        name: The family audited.
        auditor: Who audited it.
        date: When the audit was done.
        sample: How many questions were audited.
        passed: True when every audited question's gold was right.
    """

    name: str
    auditor: str
    date: datetime.date
    sample: int
    passed: bool


def record(node: object, where: str) -> Record:
    """Reads one family's audit.

    Args:
        node: The parsed entry.
        where: What the entry is, for messages.

    Returns:
        The audit.

    Raises:
        groundwork.core.errors.Invalid: A key is missing or unknown,
            or a value has the wrong type.
    """
    if not isinstance(node, Mapping) or set(node) != KEYS:
        raise errors.Invalid(f"{where} needs exactly {sorted(KEYS)}")
    name, auditor = node["name"], node["auditor"]
    date, sample, passed = node["date"], node["sample"], node["passed"]
    if not isinstance(name, str) or not WORD.match(name):
        raise errors.Invalid(f"{where}: name {name!r} is not one word")
    if not isinstance(auditor, str) or not auditor.strip():
        raise errors.Invalid(f"{where}: auditor names no one")
    if not isinstance(date, datetime.date):
        raise errors.Invalid(f"{where}: date {date!r} is not a date")
    if not isinstance(sample, int) or isinstance(sample, bool) or sample < 1:
        raise errors.Invalid(f"{where}: sample must be a positive count")
    if not isinstance(passed, bool):
        raise errors.Invalid(f"{where}: passed must be true or false")
    return Record(name, auditor.strip(), date, sample, passed)


def parse(text: str, where: str = "the audits file") -> dict[str, Record]:
    """Reads an audits file's text.

    Args:
        text: The YAML text.
        where: What the text is, for messages.

    Returns:
        Each family's audit, by family name.

    Raises:
        groundwork.core.errors.Invalid: The text is not valid YAML,
            holds another key, or an entry is malformed or repeated.
    """
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise errors.Invalid(f"{where}: {error}") from error
    if not isinstance(document, Mapping) or set(document) != {"families"}:
        raise errors.Invalid(f"{where} holds one key, families")
    entries = document["families"]
    if not isinstance(entries, list):
        raise errors.Invalid(f"{where}: families must be a list")
    found: dict[str, Record] = {}
    for index, entry in enumerate(entries):
        audited = record(entry, f"{where}: families[{index}]")
        if audited.name in found:
            raise errors.Invalid(f"{where}: {audited.name} repeats")
        found[audited.name] = audited
    return found


def load(path: pathlib.Path) -> dict[str, Record]:
    """Reads the audits file evaluation.audits names.

    Args:
        path: The file.

    Returns:
        Each family's audit, by family name.

    Raises:
        groundwork.core.errors.Invalid: The file cannot be read or is
            malformed.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise errors.Invalid(f"{path}: {error}") from error
    return parse(text, str(path))


def hold(questions: Sequence[values.Question]) -> bool:
    """Checks a family's metamorphic relations on its dual gold.

    Args:
        questions: One family's questions whose gold is dual.

    Returns:
        True when the family has relations, and every question's
        gold quantities let at least one be evaluated and break
        none; False when there is no question.
    """
    if not questions:
        return False
    for question in questions:
        names = metamorphic.relations(question.family)
        gold = question.gold
        checked = [
            metamorphic.CHECKS[name](gold.terms, gold.tolerance)
            for name in names
        ]
        if False in checked or all(found is None for found in checked):
            return False
    return True


def audit(
    questions: Sequence[values.Question], records: Mapping[str, Record]
) -> dict[str, report.Audit]:
    """Builds the audits of every family whose gold is dual.

    Args:
        questions: Every question of the run, from every pool.
        records: The audits people recorded, by family name.

    Returns:
        Each family with dual gold, by name: whether its relations
        hold on the gold, and whether its recorded audit passed. A
        family with no record has not passed.
    """
    families: dict[str, list[values.Question]] = {}
    for question in questions:
        if question.gold.oracle == DUAL:
            families.setdefault(question.family, []).append(question)
    return {
        family: report.Audit(
            relations=hold(found),
            passed=family in records and records[family].passed,
        )
        for family, found in sorted(families.items())
    }
