# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The attester mutation: a metric loses its attester.

Without an attester a metric's value must never be shown as attested.
Dropping it tests that the evaluation's attestation check notices.
The attester is the frontmatter key "attester", which concepts keep
among their extensions.

Example:
    >>> from groundwork.core import values
    >>> pat = values.Concept(
    ...     path="metrics/pat", kind="Attested Computation",
    ...     extensions={"attester": {"resource": "pat.attest.sql"}})
    >>> [mutated] = Attester().mutate([pat])
    >>> "attester" in mutated.extensions
    False
"""

import dataclasses
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values

KEY = "attester"


class Attester:
    """Drops the attester of the first metric that has one.

    Attributes:
        name: The mutation's name, "attester".
    """

    name = "attester"

    def mutate(
        self, concepts: Sequence[values.Concept]
    ) -> Sequence[values.Concept]:
        """Removes one metric's attester in a copy of the bundle.

        Args:
            concepts: The bundle's concepts, left unchanged.

        Returns:
            The concepts with the first attester extension removed.

        Raises:
            groundwork.core.errors.Invalid: No concept has an attester.
        """
        for index, concept in enumerate(concepts):
            if KEY not in concept.extensions:
                continue
            mutated = list(concepts)
            kept = {k: v for k, v in concept.extensions.items() if k != KEY}
            mutated[index] = dataclasses.replace(concept, extensions=kept)
            return mutated
        raise errors.Invalid("no concept has an attester to drop")
