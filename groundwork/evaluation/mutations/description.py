# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The description mutation: two concepts trade descriptions.

Descriptions are the meaning layer the full arm adds. Swapping two of
them leaves every name and binding intact but misleads retrieval, so
the evaluation must show a drop.

Example:
    >>> from groundwork.core import values
    >>> first = values.Concept(path="a", kind="Reference",
    ...                        description="Orders placed.")
    >>> second = values.Concept(path="b", kind="Reference",
    ...                         description="Customers.")
    >>> [c.description for c in Description().mutate([first, second])]
    ['Customers.', 'Orders placed.']
"""

import dataclasses
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values


class Description:
    """Swaps the descriptions of the first two that differ.

    Attributes:
        name: The mutation's name, "description".
    """

    name = "description"

    def mutate(
        self, concepts: Sequence[values.Concept]
    ) -> Sequence[values.Concept]:
        """Swaps two concepts' descriptions in a copy of the bundle.

        Args:
            concepts: The bundle's concepts, left unchanged.

        Returns:
            The concepts with the first described concept's
            description swapped with the next concept described
            differently.

        Raises:
            groundwork.core.errors.Invalid: Fewer than two concepts
                have distinct descriptions.
        """
        described = [
            index
            for index, concept in enumerate(concepts)
            if concept.description
        ]
        for later in described[1:]:
            first = concepts[described[0]]
            second = concepts[later]
            if first.description == second.description:
                continue
            mutated = list(concepts)
            mutated[described[0]] = dataclasses.replace(
                first, description=second.description
            )
            mutated[later] = dataclasses.replace(
                second, description=first.description
            )
            return mutated
        raise errors.Invalid("no two concepts have distinct descriptions")
