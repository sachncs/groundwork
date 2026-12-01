# Copyright 2026 The Groundwork Authors. All rights reserved.
"""The generator: families instantiated into questions with gold.

The generator reads the question families and the universe they draw
on, asks an oracle to instantiate each family, and words every
question from the family's one canonical template. Agents add
paraphrases later; the gold never changes with the wording. Questions
are split between development and holdout within each family, by a
stable hash of the question's name, so every family is in holdout.

Example:
    >>> from groundwork.evaluation.families import generator, universe
    >>> needle = generator.Family(
    ...     name="needle", template="What was {line} for {entity}?",
    ...     judge="number")
    >>> world = universe.Universe(decoys=0)
    >>> questions = generator.Generator(world, [needle]).questions(7, 4)
    >>> [question.split.value for question in questions].count("holdout")
    1
"""

import dataclasses
import hashlib
import pathlib
import random
from collections.abc import Mapping, Sequence
from typing import Any

import yaml

from groundwork.core import errors
from groundwork.core import values
from groundwork.evaluation.families import oracles
from groundwork.evaluation.families import universe


@dataclasses.dataclass(frozen=True, slots=True)
class Family:
    """A template that generates questions, as families.yaml states it.

    Attributes:
        name: The family's name, which also names its oracle.
        template: The canonical wording, with {slot} placeholders.
        judge: The name of the judge that scores its questions.
        oracle: "construction", "authority", "dual" or "metamorphic".
        expect: The outcome its questions expect.
        tests: The capabilities it tests, used as question tags.
        identity: The test identity its questions run as, if any.
        scenario: Templates for the simulator's opening and hidden
            intent, for multi-turn families.
        universe: The universe it draws on: "finance" or "retail".
        gates: False when its questions are reported but never gate.
        parameters: The lists its oracle draws parameters from.
        metamorphic: Its metamorphic relations, in words.
    """

    name: str
    template: str
    judge: str
    oracle: str = "construction"
    expect: values.Expectation = values.Expectation.ANSWERED
    tests: tuple[str, ...] = ()
    identity: str | None = None
    scenario: values.Scenario | None = None
    universe: str = "finance"
    gates: bool = True
    parameters: Mapping[str, tuple[object, ...]] = dataclasses.field(
        default_factory=dict
    )
    metamorphic: tuple[str, ...] = ()

    @classmethod
    def parse(cls, entry: Mapping[str, Any]) -> "Family":
        """Reads one family from its families.yaml entry.

        Args:
            entry: The parsed entry.

        Returns:
            The family.

        Raises:
            groundwork.core.errors.Invalid: A required key is missing
                or a value has the wrong type.
        """
        try:
            scenario = entry.get("scenario")
            parameters = entry.get("parameters") or {}
            identity = entry.get("identity")
            return cls(
                name=str(entry["name"]),
                template=str(entry.get("template", "")),
                judge=str(entry["judge"]),
                oracle=str(entry.get("oracle", "construction")),
                expect=values.Expectation(entry.get("expect", "answered")),
                tests=tuple(str(test) for test in entry.get("tests", ())),
                identity=None if identity is None else str(identity),
                scenario=(
                    None
                    if scenario is None
                    else values.Scenario(
                        opening=str(scenario["opening"]),
                        intent=str(scenario["intent"]),
                    )
                ),
                universe=str(entry.get("universe", "finance")),
                gates=bool(entry.get("gates", True)),
                parameters={
                    str(key): tuple(options)
                    for key, options in dict(parameters).items()
                },
                metamorphic=tuple(
                    str(relation) for relation in entry.get("metamorphic", ())
                ),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise errors.Invalid(f"bad family {entry!r}: {error}") from error


def hashed(name: str) -> str:
    """Gives the stable hash a question's split is decided by.

    Args:
        name: The question's name.

    Returns:
        The hexadecimal SHA-256 of the name.
    """
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


@dataclasses.dataclass(frozen=True, slots=True)
class Generator:
    """Turns question families into questions with gold.

    Attributes:
        universe: The finance universe every construction oracle
            reads.
        families: The families to instantiate, in order.
        holdout: The share of each family's questions held out for
            the deploy gate.
    """

    universe: universe.Universe
    families: Sequence[Family]
    holdout: float = 0.3

    @classmethod
    def load(
        cls, families: pathlib.Path, root: pathlib.Path | None = None
    ) -> "Generator":
        """Reads the families file and the finance universe it names.

        Args:
            families: The families file, such as
                questions/families.yaml.
            root: The directory the file's universe paths are relative
                to; by default the repository root, the parent of the
                families file's directory.

        Returns:
            The generator.

        Raises:
            groundwork.core.errors.Invalid: The file is malformed or
                names no finance universe.
        """
        spec = yaml.safe_load(families.read_text(encoding="utf-8"))
        anchor = families.parent.parent if root is None else root
        try:
            path = anchor / str(spec["universes"]["finance"])
            holdout = float(spec["instantiation"]["split"]["holdout"])
            entries = list(spec["families"])
        except (KeyError, TypeError, ValueError) as error:
            raise errors.Invalid(f"{families}: {error}") from error
        return cls(
            universe=universe.Universe.load(path),
            families=tuple(Family.parse(entry) for entry in entries),
            holdout=holdout,
        )

    def questions(self, seed: int, count: int) -> tuple[values.Question, ...]:
        """Instantiates every family a number of times.

        Args:
            seed: The seed for every parameter choice.
            count: How many questions per family.

        Returns:
            The questions, family by family, each in its split. The
            same seed and count always give the same questions.

        Raises:
            groundwork.core.errors.Invalid: A family has no oracle, or
                the universe cannot instantiate it.
        """
        oracle = oracles.Oracle(self.universe, self.universe.generate())
        questions: list[values.Question] = []
        for family in self.families:
            rng = random.Random(f"{seed}/{family.name}")
            asked = [
                self.ask(family, oracle, rng, f"{family.name}-{seed}-{index}")
                for index in range(count)
            ]
            questions.extend(self.split(asked))
        return tuple(questions)

    def ask(
        self,
        family: Family,
        oracle: oracles.Oracle,
        rng: random.Random,
        name: str,
    ) -> values.Question:
        """Instantiates one question of a family.

        A family on another universe, such as retail, gets a
        placeholder: its wording comes from a synthesizer agent and
        its gold from two solvers, so it never gates.

        Args:
            family: The family.
            oracle: The oracle over the finance universe.
            rng: The family's seeded random source.
            name: The question's stable name.

        Returns:
            The question, in the development split.
        """
        if family.universe != "finance":
            return values.Question(
                name=name,
                text=family.template,
                family=family.name,
                judge=family.judge,
                gold=values.Gold(kind="rows", value=None, oracle="dual"),
                expect=family.expect,
                identity=family.identity,
                tags=family.tests,
                gates=False,
            )
        case = oracle.solve(family.name, family.parameters, rng)
        scenario = None
        text = family.template.format_map(case.fills)
        if family.scenario is not None:
            scenario = values.Scenario(
                opening=family.scenario.opening.format_map(case.fills),
                intent=family.scenario.intent.format_map(case.fills),
            )
            text = scenario.opening
        return values.Question(
            name=name,
            text=text,
            family=family.name,
            judge=family.judge,
            gold=case.gold,
            expect=family.expect,
            identity=family.identity,
            tags=family.tests + case.tags,
            scenario=scenario,
            gates=family.gates,
        )

    def split(
        self, questions: Sequence[values.Question]
    ) -> list[values.Question]:
        """Holds out a share of one family's questions.

        The questions whose names hash lowest are held out. At least
        one is held out and one kept whenever there are two or more,
        so every family appears in both splits.

        Args:
            questions: One family's questions.

        Returns:
            The same questions, in order, each with its split.
        """
        size = len(questions)
        held = round(self.holdout * size)
        if self.holdout > 0 and size >= 2:
            held = min(max(held, 1), size - 1)
        chosen = set(sorted((q.name for q in questions), key=hashed)[:held])
        return [
            dataclasses.replace(
                question,
                split=(
                    values.Split.HOLDOUT
                    if question.name in chosen
                    else values.Split.DEV
                ),
            )
            for question in questions
        ]
