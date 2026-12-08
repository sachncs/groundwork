# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The visibility mutation: a hidden concept becomes visible.

Abstract concepts are visible unless tagged x-groundwork-visibility.
Removing the tag exposes a restricted concept, which the evaluation's
authorization cases must catch.

Example:
    >>> from groundwork.core import values
    >>> secret = values.Concept(
    ...     path="glossary/salary", kind="Reference",
    ...     extensions={"x-groundwork-visibility": ["group:hr"]})
    >>> [mutated] = Visibility().mutate([secret])
    >>> dict(mutated.extensions)
    {}
"""

import dataclasses
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values

KEY = "x-groundwork-visibility"


class Visibility:
    """Removes the first visibility restriction in the bundle.

    Attributes:
        name: The mutation's name, "visibility".
    """

    name = "visibility"

    def mutate(
        self, concepts: Sequence[values.Concept]
    ) -> Sequence[values.Concept]:
        """Makes one restricted concept visible in a copy of the bundle.

        Args:
            concepts: The bundle's concepts, left unchanged.

        Returns:
            The concepts with the first visibility extension removed.

        Raises:
            groundwork.core.errors.Invalid: No concept is restricted.
        """
        for index, concept in enumerate(concepts):
            if KEY not in concept.extensions:
                continue
            mutated = list(concepts)
            kept = {k: v for k, v in concept.extensions.items() if k != KEY}
            mutated[index] = dataclasses.replace(concept, extensions=kept)
            return mutated
        raise errors.Invalid("no concept has a visibility restriction")
