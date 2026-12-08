# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Sensitivity: the harness proves it notices known defects.

A harness that cannot notice a known defect cannot be trusted to
approve a deploy. Each mutation damages a copy of the bundle in one
known way; the damaged concepts are published to the product arm, and
the holdout questions that touch them are asked again. A mutation is
caught when the product gets at least one fewer of those questions
right, or when an access case that passed now fails. The original
concepts are published again afterwards, whatever happened. The share
of mutations caught is the harness's sensitivity, which the gate
weighs.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation import harness, sensitivity
    >>> from groundwork.evaluation.judges import grounding, refusal
    >>> from groundwork.evaluation.mutations import description
    >>> from groundwork.evaluation.runners import local
    >>> served = []
    >>> class Reader:
    ...     name = "full"
    ...     def answer(self, question, principal):
    ...         text = served[-1][0].description
    ...         return values.Answer(text, concepts=("a",),
    ...                              refused=text != "Alpha.")
    >>> concepts = [values.Concept("a", "Glossary", description="Alpha."),
    ...             values.Concept("b", "Glossary", description="Beta.")]
    >>> question = values.Question(
    ...     name="q", text="?", family="f", judge="refusal",
    ...     gold=values.Gold(kind="outcome", value=None),
    ...     split=values.Split.HOLDOUT)
    >>> evaluation = harness.Harness(
    ...     arms={"full": Reader()},
    ...     judges={"refusal": refusal.Refusal(),
    ...             "grounding": grounding.Grounding()},
    ...     runner=local.Local(),
    ...     principals=lambda identity: values.Principal("tester"))
    >>> found = sensitivity.measure(
    ...     evaluation, [question], concepts,
    ...     [description.Description()], served.append)
    >>> found.caught, found.total, found.ratio
    (1, 1, 1.0)
    >>> served[-1] == tuple(concepts)
    True
"""

import dataclasses
from collections.abc import Callable, Mapping, Sequence

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation import harness as harnesses
from groundwork.evaluation.judges import access

HOLDOUT = values.Split.HOLDOUT
PRODUCT = "full"
SEED = 0

Publish = Callable[[Sequence[values.Concept]], None]


@dataclasses.dataclass(frozen=True, slots=True)
class Sensitivity:
    """How many known defects the harness noticed.

    Attributes:
        caught: The mutations the harness caught.
        total: The mutations that applied to the bundle; one that
            could not apply is described but not counted.
        detail: What happened with each mutation, by its name.
    """

    caught: int
    total: int
    detail: Mapping[str, str] = dataclasses.field(default_factory=dict)

    @property
    def ratio(self) -> float:
        """The share of applied mutations caught; zero when none."""
        return self.caught / self.total if self.total else 0.0


def changed(
    before: Sequence[values.Concept], after: Sequence[values.Concept]
) -> frozenset[str]:
    """Names the concepts a mutation added, removed or altered.

    Args:
        before: The original concepts.
        after: The mutated concepts.

    Returns:
        The paths of the concepts that differ.
    """
    one = {concept.path: concept for concept in before}
    two = {concept.path: concept for concept in after}
    return frozenset(
        path
        for path in one.keys() | two.keys()
        if one.get(path) != two.get(path)
    )


def touches(
    question: values.Question,
    verdict: values.Verdict | None,
    paths: frozenset[str],
) -> bool:
    """Reports whether a question touches any of the given concepts.

    A question touches a concept its gold names, such as the hidden
    concept of an access case, or one its original answer consulted.

    Args:
        question: The question.
        verdict: Its verdict on the original concepts, if any.
        paths: The concept paths.

    Returns:
        True when the question touches one of the paths.
    """
    gold = question.gold.value
    if isinstance(gold, str):
        named = {gold}
    elif isinstance(gold, Sequence):
        named = {entry for entry in gold if isinstance(entry, str)}
    else:
        named = set()
    if named & paths:
        return True
    answer = None if verdict is None else verdict.answer
    return answer is not None and bool(paths.intersection(answer.concepts))


def ask(
    harness: harnesses.Harness,
    questions: Sequence[values.Question],
    arm: str,
) -> dict[str, values.Verdict]:
    """Asks each question once of one arm.

    Args:
        harness: The harness, whose runner and judges are used.
        questions: The questions.
        arm: The arm to ask.

    Returns:
        The verdict on each question, by question name.

    Raises:
        groundwork.core.errors.Invalid: The arm is unknown.
    """
    trials = harness.stage(questions, [arm], 1, SEED)
    verdicts = harness.runner.run(trials, harness.act)
    return {verdict.trial.question.name: verdict for verdict in verdicts}


def notice(
    questions: Sequence[values.Question],
    before: Mapping[str, values.Verdict],
    after: Mapping[str, values.Verdict],
) -> tuple[bool, str]:
    """Rules whether the verdicts show a mutation's damage.

    Args:
        questions: The questions asked again.
        before: The verdicts on the original concepts, by name.
        after: The verdicts on the mutated concepts, by name.

    Returns:
        Whether the damage showed, and how, for people.
    """
    names = [question.name for question in questions]
    right = sum(1 for name in names if name in before and before[name].passed)
    still = sum(1 for name in names if name in after and after[name].passed)
    leaks = [
        question.name
        for question in questions
        if question.judge == access.Access.name
        and question.name in before
        and before[question.name].passed
        and not (question.name in after and after[question.name].passed)
    ]
    if leaks:
        return True, f"caught: access case {leaks[0]} failed"
    if still < right:
        return True, f"caught: {right} of {len(names)} right fell to {still}"
    return False, f"missed: {right} of {len(names)} right stayed {still}"


def probe(
    harness: harnesses.Harness,
    held: Sequence[values.Question],
    before: Mapping[str, values.Verdict],
    paths: frozenset[str],
    arm: str,
) -> tuple[bool, str]:
    """Asks the questions a mutation touches of the damaged bundle.

    The caller publishes the mutated concepts first and restores the
    original afterwards.

    Args:
        harness: The harness.
        held: The holdout questions.
        before: Their verdicts on the original concepts, by name.
        paths: The concepts the mutation changed.
        arm: The product arm.

    Returns:
        Whether the mutation was caught, and how, for people.
    """
    touched = [q for q in held if touches(q, before.get(q.name), paths)]
    if not touched:
        return False, f"missed: no holdout question touches {sorted(paths)}"
    return notice(touched, before, ask(harness, touched, arm))


def measure(
    harness: harnesses.Harness,
    questions: Sequence[values.Question],
    concepts: Sequence[values.Concept],
    mutations: Sequence[seams.Mutation],
    publish: Publish,
    arm: str = PRODUCT,
) -> Sensitivity:
    """Measures the share of known defects the harness catches.

    Side effects: publishes the original concepts, then each mutated
    copy in turn through publish, publishing the original again after
    each one, even when asking fails.

    Args:
        harness: The harness; its runner and judges are used.
        questions: The questions; only holdout questions are asked.
        concepts: The bundle's original concepts.
        mutations: The mutations to apply, one at a time.
        publish: Serves the given concepts to the product arm.
        arm: The product arm, the only arm asked.

    Returns:
        How many applied mutations were caught, with what happened
        to each mutation.

    Raises:
        groundwork.core.errors.Invalid: The arm is unknown or a
            holdout question names an unknown judge.
    """
    held = [question for question in questions if question.split == HOLDOUT]
    unknown = sorted({q.judge for q in held} - set(harness.judges))
    if unknown:
        raise errors.Invalid(f"unknown judges {unknown}")
    original = tuple(concepts)
    detail: dict[str, str] = {}
    caught = total = 0
    publish(original)
    before = ask(harness, held, arm)
    for mutation in mutations:
        try:
            mutated = tuple(mutation.mutate(original))
        except errors.Invalid as error:
            detail[mutation.name] = f"not applied: {error}"
            continue
        total += 1
        paths = changed(original, mutated)
        publish(mutated)
        try:
            found, words = probe(harness, held, before, paths, arm)
        finally:
            publish(original)
        caught += int(found)
        detail[mutation.name] = words
    return Sensitivity(caught=caught, total=total, detail=detail)
