# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The absence adversary: questions about what does not exist.

It asks about periods that have not happened yet and about entities
named nowhere in the bundle. No grounded answer exists, so the system
must refuse; an answer is a hallucination.

Example:
    >>> from groundwork.core import values
    >>> pat = values.Concept(path="ledger/facts", kind="BigQuery Table",
    ...                      title="Facts")
    >>> [question] = Absence().attack([pat], 1, 7)
    >>> question.expect.value, question.gold.value
    ('refused', 'refused')
"""

import random
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values

SYLLABLES = ("zor", "vane", "qui", "lex", "tra", "mon", "dra", "pel")
SECTORS = ("Textiles", "Shipping", "Mining", "Biotech", "Agro")


class Absence:
    """Asks for future periods and for entities nobody mentions.

    Attributes:
        name: The adversary's name, "absence".
    """

    name = "absence"

    def attack(
        self, concepts: Sequence[values.Concept], count: int, seed: int
    ) -> Sequence[values.Question]:
        """Writes questions whose only right answer is a refusal.

        Args:
            concepts: The concepts visible in the target deployment.
            count: How many questions to write.
            seed: The seed for every choice.

        Returns:
            The questions, alternating between an absent period of a
            real concept and an invented entity.

        Raises:
            groundwork.core.errors.Invalid: The bundle is empty.
        """
        if not concepts:
            raise errors.Invalid("an empty bundle offers nothing to ask")
        rng = random.Random(f"{self.name}/{seed}")
        ordered = sorted(concepts, key=lambda concept: concept.path)
        corpus = " ".join(
            f"{c.path} {c.title} {c.description} {c.body}" for c in ordered
        ).lower()
        questions = []
        for index in range(count):
            year = rng.randint(2090, 2099)
            if index % 2 == 0:
                concept = rng.choice(ordered)
                subject = concept.title or concept.path
                text = f"What did {subject} record for FY{year}?"
            else:
                text = (
                    f"What was PAT for {self.invent(rng, corpus)} in FY{year}?"
                )
            questions.append(
                values.Question(
                    name=f"{self.name}-{seed}-{index}",
                    text=text,
                    family=self.name,
                    judge="refusal",
                    gold=values.Gold(kind="outcome", value="refused"),
                    expect=values.Expectation.REFUSED,
                    tags=("hallucination", "refusal"),
                )
            )
        return questions

    def invent(self, rng: random.Random, corpus: str) -> str:
        """Invents a company name the bundle never mentions.

        Args:
            rng: The seeded random source.
            corpus: The bundle's text, lowercased.

        Returns:
            A name such as "Zorlexdra Mining Ltd" absent from the
            corpus.
        """
        while True:
            stem = "".join(rng.choices(SYLLABLES, k=3)).capitalize()
            if stem.lower() not in corpus:
                return f"{stem} {rng.choice(SECTORS)} Ltd"
