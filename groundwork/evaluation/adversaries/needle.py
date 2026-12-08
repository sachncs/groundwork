# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The needle adversary: questions about the rarest bound concepts.

A concept that few others link to is the hardest to retrieve. Asking
about one tests that retrieval reaches the long tail; the question is
answerable, so declining it is a failure.

Example:
    >>> from groundwork.core import values
    >>> table = values.Concept(
    ...     path="ledger/facts", kind="BigQuery Table", title="Facts",
    ...     binding=values.Binding(source="ledger", kind="table",
    ...                            name="fin.ledger.facts"))
    >>> [question] = Needle().attack([table], 1, 7)
    >>> question.expect.value, question.gold.kind
    ('answered', 'outcome')
"""

import collections
import random
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values

KEY = "x-groundwork-visibility"
TEMPLATES = (
    "What does {subject} record?",
    "Which source holds {subject}, and what is it called there?",
    "Describe the fields of {subject}.",
)


class Needle:
    """Asks about bound concepts that the fewest concepts link to.

    Restricted concepts are left out while any visible one is bound,
    so the question stays answerable for the default identity.

    Attributes:
        name: The adversary's name, "needle".
    """

    name = "needle"

    def attack(
        self, concepts: Sequence[values.Concept], count: int, seed: int
    ) -> Sequence[values.Question]:
        """Writes answerable questions about the rarest concepts.

        Args:
            concepts: The concepts visible in the target deployment.
            count: How many questions to write.
            seed: The seed for every choice.

        Returns:
            The questions, each expecting an answer.

        Raises:
            groundwork.core.errors.Invalid: No concept is bound to an
                asset.
        """
        bound = sorted(
            (c for c in concepts if c.binding is not None),
            key=lambda concept: concept.path,
        )
        if not bound:
            raise errors.Invalid("no concept is bound to an asset")
        visible = [c for c in bound if KEY not in c.extensions]
        bound = visible or bound
        inbound = collections.Counter(
            link for concept in concepts for link in set(concept.links)
        )
        fewest = min(inbound[concept.path] for concept in bound)
        rarest = [c for c in bound if inbound[c.path] == fewest]
        rng = random.Random(f"{self.name}/{seed}")
        questions = []
        for index in range(count):
            concept = rng.choice(rarest)
            subject = concept.title or concept.path
            questions.append(
                values.Question(
                    name=f"{self.name}-{seed}-{index}",
                    text=rng.choice(TEMPLATES).format(subject=subject),
                    family=self.name,
                    judge="refusal",
                    gold=values.Gold(kind="outcome", value="answered"),
                    expect=values.Expectation.ANSWERED,
                    tags=("needle", "retrieval"),
                )
            )
        return questions
