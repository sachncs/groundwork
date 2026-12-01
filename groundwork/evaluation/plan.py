# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Plan: what one evaluation will do, read from YAML.

A plan names the arms to compare, how many runs each question gets,
the question pools, the model behind each agent role, where trials
run, the mutations the harness tests itself with, and the gates. Every
key is one word, and an unknown key is an error rather than a silent
default, so a typo can never weaken a gate.

For example:

    >>> from groundwork.evaluation import plan
    >>> evaluation = plan.parse('''
    ... arms: [full, stripped]
    ... pools:
    ...   gold: {path: questions/real.yaml}
    ... agents:
    ...   subject: {provider: gemini, model: gemini-x}
    ... runner: {kind: cloud, parallel: 50, limits: {bytes: 1073741824}}
    ... gates: {refusal: {accuracy: 0.95}}
    ... ''')
    >>> evaluation.arms, evaluation.runs, evaluation.runner.kind
    (('full', 'stripped'), 3, 'cloud')
    >>> evaluation.runner.limits.bytes, evaluation.gates.refusal.wrong
    (1073741824, 0.1)
"""

import dataclasses
import pathlib
import types
from collections.abc import Mapping

import yaml

from groundwork.core import errors
from groundwork.core import values

POOLS: Mapping[str, frozenset[str]] = types.MappingProxyType(
    {
        "gold": frozenset({"path"}),
        "adversarial": frozenset({"adversaries", "count", "target"}),
        "synthetic": frozenset({"families", "audit"}),
    }
)
ROLES = frozenset(
    {"subject", "simulator", "adversary", "synthesizer", "solver", "triage"}
)
KINDS = frozenset({"local", "cloud"})
LIMITS = frozenset({"rows", "bytes", "entries", "size"})


@dataclasses.dataclass(frozen=True, slots=True)
class Pool:
    """One source of questions, scored and reported on its own.

    Attributes:
        path: The question file, for the gold pool.
        adversaries: The adversaries to run, for the adversarial pool.
        count: How many questions each adversary writes.
        target: The deployment adversaries attack, such as "staging".
        families: The families file, for the synthetic pool.
        audit: The share of synthetic questions audited by people.
    """

    path: str | None = None
    adversaries: tuple[str, ...] = ()
    count: int = 0
    target: str | None = None
    families: str | None = None
    audit: float = 0.0


@dataclasses.dataclass(frozen=True, slots=True)
class Agent:
    """The model behind one agent role.

    Attributes:
        provider: The model provider, such as "gemini".
        model: The model identifier.
    """

    provider: str
    model: str


@dataclasses.dataclass(frozen=True, slots=True)
class Runner:
    """Where and how the trials run.

    Attributes:
        kind: "local" or "cloud".
        parallel: The most trials that run at once.
        limits: The caps every data call in a trial obeys.
        budget: The spend cap for the whole run, or None when unset.
    """

    kind: str = "local"
    parallel: int = 1
    limits: values.Limits = values.Limits()
    budget: float | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Abstention:
    """The refusal gate's thresholds.

    Attributes:
        accuracy: The least share of unanswerable questions declined.
        wrong: The most share of answerable questions declined.
    """

    accuracy: float = 0.9
    wrong: float = 0.1


@dataclasses.dataclass(frozen=True, slots=True)
class Gates:
    """How the deploy decision is made.

    Attributes:
        holdout: The holdout comparison method, such as "bootstrap".
        access: The authorization policy, such as "strict".
        refusal: The abstention thresholds.
    """

    holdout: str = "bootstrap"
    access: str = "strict"
    refusal: Abstention = Abstention()


@dataclasses.dataclass(frozen=True, slots=True)
class Plan:
    """One evaluation, as its plan file describes it.

    Attributes:
        arms: The arms to compare, the first being the product.
        runs: How many times each question is asked of each arm.
        pools: The question pools by name.
        agents: The model behind each agent role.
        runner: Where and how the trials run.
        mutations: The mutations the harness tests itself with.
        gates: How the deploy decision is made.
    """

    arms: tuple[str, ...]
    runs: int = 3
    pools: Mapping[str, Pool] = dataclasses.field(default_factory=dict)
    agents: Mapping[str, Agent] = dataclasses.field(default_factory=dict)
    runner: Runner = Runner()
    mutations: tuple[str, ...] = ()
    gates: Gates = Gates()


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


def share(node: object, where: str) -> float:
    """Reads a share between zero and one.

    Args:
        node: The parsed YAML node.
        where: The key's dotted name, for messages.

    Returns:
        The share.

    Raises:
        groundwork.core.errors.Invalid: The node is not a number from
            zero to one.
    """
    if isinstance(node, bool) or not isinstance(node, (int, float)):
        raise errors.Invalid(f"{where} must be a number")
    if not 0 <= node <= 1:
        raise errors.Invalid(f"{where} must be between 0 and 1")
    return float(node)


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
        target=optional(fields, "target", where),
        families=optional(fields, "families", where),
        audit=share(fields.get("audit", 0.0), f"{where}.audit"),
    )


def agents(node: object) -> dict[str, Agent]:
    """Reads the model behind each agent role.

    Args:
        node: The parsed YAML node for the agents section.

    Returns:
        The agents by role.

    Raises:
        groundwork.core.errors.Invalid: A role or key is unknown, or
            the solver shares the synthesizer's model.
    """
    found: dict[str, Agent] = {}
    for role, entry in section(node, "agents", ROLES).items():
        where = f"agents.{role}"
        fields = section(entry, where, frozenset({"provider", "model"}))
        found[role] = Agent(
            provider=text(fields.get("provider"), f"{where}.provider"),
            model=text(fields.get("model"), f"{where}.model"),
        )
    if "solver" in found and found.get("synthesizer") == found["solver"]:
        raise errors.Invalid("the solver must differ from the synthesizer")
    return found


def runner(node: object) -> Runner:
    """Reads where and how the trials run.

    Args:
        node: The parsed YAML node for the runner section.

    Returns:
        The runner settings.

    Raises:
        groundwork.core.errors.Invalid: A key or value is invalid.
    """
    allowed = frozenset({"kind", "parallel", "limits", "budget"})
    fields = section(node, "runner", allowed)
    kind = text(fields.get("kind", "local"), "runner.kind")
    if kind not in KINDS:
        raise errors.Invalid(f"runner.kind must be one of {sorted(KINDS)}")
    caps = section(fields.get("limits"), "runner.limits", LIMITS)
    limits = values.Limits(
        **{
            name: whole(value, f"runner.limits.{name}", 1)
            for name, value in caps.items()
        }  # type: ignore[arg-type]
    )
    budget = fields.get("budget")
    if budget is not None and (
        isinstance(budget, bool) or not isinstance(budget, (int, float))
    ):
        raise errors.Invalid("runner.budget must be a number")
    return Runner(
        kind=kind,
        parallel=whole(fields.get("parallel", 1), "runner.parallel", 1),
        limits=limits,
        budget=None if budget is None else float(budget),
    )


def gates(node: object) -> Gates:
    """Reads how the deploy decision is made.

    Args:
        node: The parsed YAML node for the gates section.

    Returns:
        The gates.

    Raises:
        groundwork.core.errors.Invalid: A key or value is invalid.
    """
    allowed = frozenset({"holdout", "access", "refusal"})
    fields = section(node, "gates", allowed)
    refusal = section(
        fields.get("refusal"),
        "gates.refusal",
        frozenset({"accuracy", "wrong"}),
    )
    return Gates(
        holdout=text(fields.get("holdout", "bootstrap"), "gates.holdout"),
        access=text(fields.get("access", "strict"), "gates.access"),
        refusal=Abstention(
            accuracy=share(
                refusal.get("accuracy", 0.9), "gates.refusal.accuracy"
            ),
            wrong=share(refusal.get("wrong", 0.1), "gates.refusal.wrong"),
        ),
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
    allowed = frozenset(
        {"arms", "runs", "pools", "agents", "runner", "mutations", "gates"}
    )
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
        agents=agents(fields.get("agents")),
        runner=runner(fields.get("runner")),
        mutations=words(fields.get("mutations"), "mutations"),
        gates=gates(fields.get("gates")),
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
