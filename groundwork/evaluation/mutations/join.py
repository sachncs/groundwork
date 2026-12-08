# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The join mutation: an inferred join goes missing.

A harness that cannot notice a deleted join cannot be trusted to
approve a deploy. Joins are listed in a concept's x-groundwork-joins
extension, each a mapping with a "target" concept path and an
"inferred" flag; the body's links name the same targets.

Example:
    >>> from groundwork.core import values
    >>> orders = values.Concept(
    ...     path="sales/orders", kind="BigQuery Table",
    ...     links=("sales/customers",),
    ...     extensions={"x-groundwork-joins": [
    ...         {"target": "sales/customers", "inferred": True}]})
    >>> [mutated] = Join().mutate([orders])
    >>> mutated.links, mutated.extensions["x-groundwork-joins"]
    ((), [])
"""

import dataclasses
from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import values

KEY = "x-groundwork-joins"


class Join:
    """Removes the first inferred join and the link it rests on.

    Attributes:
        name: The mutation's name, "join".
    """

    name = "join"

    def mutate(
        self, concepts: Sequence[values.Concept]
    ) -> Sequence[values.Concept]:
        """Deletes the first inferred join from a copy of the bundle.

        Args:
            concepts: The bundle's concepts, left unchanged.

        Returns:
            The concepts with the first concept's first inferred join
            removed from its joins extension, and the first link to
            that join's target removed from its links.

        Raises:
            groundwork.core.errors.Invalid: No concept has an inferred
                join.
        """
        mutated = list(concepts)
        for index, concept in enumerate(concepts):
            listed = concept.extensions.get(KEY)
            joins = list(listed) if isinstance(listed, (list, tuple)) else []
            found = [
                position
                for position, join in enumerate(joins)
                if isinstance(join, Mapping) and join.get("inferred")
            ]
            if not found:
                continue
            removed = joins.pop(found[0])
            links = list(concept.links)
            target = removed.get("target")
            if target in links:
                links.remove(target)
            mutated[index] = dataclasses.replace(
                concept,
                links=tuple(links),
                extensions={**concept.extensions, KEY: joins},
            )
            return mutated
        raise errors.Invalid("no concept has an inferred join to remove")
