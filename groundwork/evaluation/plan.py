# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Plan: what one evaluation will do, read from YAML.

A plan names the arms to compare, how many runs each question gets,
the question pools, where trials run and the mutations the harness
tests itself with. Every key is one word, and an unknown key is an
error rather than a silent default, so a typo can never weaken a
gate. The gate's thresholds live in groundwork.yaml, not here.

For example:

    >>> from groundwork.evaluation import plan
    >>> evaluation = plan.parse('''
    ... arms: [full, stripped]
    ... pools:
    ...   gold: {path: questions/real.yaml}
    ... runner: {kind: cloud, parallel: 50}
    ... mutations: [scale]
    ... ''')
    >>> evaluation.arms, evaluation.runs, evaluation.runner.kind
    (('full', 'stripped'), 3, 'cloud')
    >>> evaluation.pools["gold"].path, evaluation.mutations
    ('questions/real.yaml', ('scale',))
"""

import dataclasses
import pathlib
import types
from collections.abc import Mapping

import yaml

from groundwork.core import errors

POOLS: Mapping[str, frozenset[str]] = types.MappingProxyType(
    {
        "gold": frozenset({"path"}),
        "adversarial": frozenset({"adversaries", "count"}),
        "synthetic": frozenset({"families"}),
    }
)
KINDS = frozenset({"local", "cloud"})


@dataclasses.dataclass(frozen=True, slots=True)
class Pool:
    """One source of questions, scored and reported on its own.

    Attributes:
        path: The question file, for the gold pool.
        adversaries: The adversaries to run, for the adversarial pool.
        count: How many questions each adversary writes.
        families: The families file, for the synthetic pool.
    """

    path: str | None = None
    adversaries: tuple[str, ...] = ()
    count: int = 0
    families: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Runner:
    """Where and how the trials run.

    Attributes:
        kind: "local" or "cloud".
        parallel: The most trials that run at once.
    """

    kind: str = "local"
    parallel: int = 1


@dataclasses.dataclass(frozen=True, slots=True)
class Plan:
    """One evaluation, as its plan file describes it.

    Attributes:
        arms: The arms to compare, the first being the product.
        runs: How many times each question is asked of each arm.
        pools: The question pools by name.
        runner: Where and how the trials run.
        mutations: The mutations the harness tests itself with.
    """

    arms: tuple[str, ...]
    runs: int = 3
    pools: Mapping[str, Pool] = dataclasses.field(default_factory=dict)
    runner: Runner = Runner()
    mutations: tuple[str, ...] = ()


def section(
    node: object, where: str, allowed: frozenset[str]
) -> Mapping[str, object]:
    """Reads a mapping whose keys must all be known.

    Args:
        node: The parsed YAML node, or None for an empty section.
        where: The section's dotted name, for messages.
        allowed: The keys the section may hold.

    Returns:
        The mapping.

    Raises:
        groundwork.core.errors.Invalid: The node is not a mapping or
            holds an unknown key.
    """
    if node is None:
        return {}
    if not isinstance(node, Mapping):
        raise errors.Invalid(f"{where} must be a mapping")
    unknown = sorted(str(key) for key in node if key not in allowed)
    if unknown:
        raise errors.Invalid(f"unknown keys in {where}: {unknown}")
    return node


def words(node: object, where: str) -> tuple[str, ...]:
    """Reads a list of names.

    Args:
        node: The parsed YAML node, or None for an empty list.
        where: The key's dotted name, for messages.

    Returns:
        The names.

    Raises:
        groundwork.core.errors.Invalid: The node is not a list of text.
    """
    if node is None:
        return ()
    if not isinstance(node, list) or not all(
        isinstance(word, str) for word in node
    ):
        raise errors.Invalid(f"{where} must be a list of names")
    return tuple(node)


def whole(node: object, where: str, least: int) -> int:
    """Reads a whole number with a lower bound.

    Args:
        node: The parsed YAML node.
        where: The key's dotted name, for messages.
        least: The smallest value allowed.

    Returns:
        The number.

    Raises:
        groundwork.core.errors.Invalid: The node is not a whole number
            of at least the bound.
    """
    if isinstance(node, bool) or not isinstance(node, int) or node < least:
        raise errors.Invalid(f"{where} must be a whole number >= {least}")
    return node


def text(node: object, where: str) -> str:
    """Reads a piece of text.

    Args:
        node: The parsed YAML node.
        where: The key's dotted name, for messages.

    Returns:
        The text.

    Raises:
        groundwork.core.errors.Invalid: The node is not text.
    """
    if not isinstance(node, str):
        raise errors.Invalid(f"{where} must be text")
    return node


def optional(fields: Mapping[str, object], key: str, where: str) -> str | None:
    """Reads a piece of text that may be absent.

    Args:
        fields: The section holding the key.
        key: The key to read.
        where: The section's dotted name, for messages.

    Returns:
        The text, or None when the key is absent.

    Raises:
        groundwork.core.errors.Invalid: The value is not text.
    """
    if key not in fields:
        return None
    return text(fields[key], f"{where}.{key}")


def pool(name: str, node: object) -> Pool:
    """Reads one question pool.

    Args:
        name: The pool's name: "gold", "adversarial" or "synthetic".
        node: The parsed YAML node.

    Returns:
        The pool.

    Raises:
        groundwork.core.errors.Invalid: The pool is unknown or invalid.
    """
    if name not in POOLS:
        raise errors.Invalid(f"unknown pool {name!r}")
    where = f"pools.{name}"
    fields = section(node, where, POOLS[name])
    return Pool(
        path=optional(fields, "path", where),
        adversaries=words(fields.get("adversaries"), f"{where}.adversaries"),
        count=whole(fields.get("count", 0), f"{where}.count", 0),
        families=optional(fields, "families", where),
    )


def runner(node: object) -> Runner:
    """Reads where and how the trials run.

    Args:
        node: The parsed YAML node for the runner section.

    Returns:
        The runner settings.

    Raises:
        groundwork.core.errors.Invalid: A key or value is invalid.
    """
    fields = section(node, "runner", frozenset({"kind", "parallel"}))
    kind = text(fields.get("kind", "local"), "runner.kind")
    if kind not in KINDS:
        raise errors.Invalid(f"runner.kind must be one of {sorted(KINDS)}")
    return Runner(
        kind=kind,
        parallel=whole(fields.get("parallel", 1), "runner.parallel", 1),
    )


def build(document: object) -> Plan:
    """Builds a plan from a parsed YAML document.

    Args:
        document: The parsed plan file.

    Returns:
        The plan.

    Raises:
        groundwork.core.errors.Invalid: A key is unknown, a value is
            invalid, or no arm is named.
    """
    allowed = frozenset({"arms", "runs", "pools", "runner", "mutations"})
    fields = section(document, "plan", allowed)
    arms = words(fields.get("arms"), "arms")
    if not arms:
        raise errors.Invalid("a plan must name at least one arm")
    return Plan(
        arms=arms,
        runs=whole(fields.get("runs", 3), "runs", 1),
        pools={
            str(name): pool(str(name), node)
            for name, node in section(
                fields.get("pools"), "pools", frozenset(POOLS)
            ).items()
        },
        runner=runner(fields.get("runner")),
        mutations=words(fields.get("mutations"), "mutations"),
    )


def parse(source: str) -> Plan:
    """Reads a plan from YAML text.

    Args:
        source: The plan file's text.

    Returns:
        The plan.

    Raises:
        groundwork.core.errors.Invalid: The text is not YAML or not a
            valid plan.
    """
    try:
        document = yaml.safe_load(source)
    except yaml.YAMLError as error:
        raise errors.Invalid(f"the plan is not YAML: {error}") from error
    return build(document)


def load(path: pathlib.Path) -> Plan:
    """Reads a plan file.

    Args:
        path: The plan file, such as questions/plan.yaml.

    Returns:
        The plan.

    Raises:
        groundwork.core.errors.Invalid: The file is not a valid plan.
    """
    return parse(path.read_text(encoding="utf-8"))
