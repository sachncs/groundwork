# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The scale mutation: a stated unit grows a hundredfold.

Financial concepts state the unit their figures are in. Changing the
first "lakhs" in a concept body to "crores" multiplies every figure it
governs by one hundred, which numeric judges must catch.

Example:
    >>> from groundwork.core import values
    >>> facts = values.Concept(path="ledger/facts", kind="BigQuery Table",
    ...                        body="Values are in Lakhs of rupees.")
    >>> Scale().mutate([facts])[0].body
    'Values are in Crores of rupees.'
"""

import dataclasses
import re
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import values

UNIT = re.compile(r"\blakhs\b", re.IGNORECASE)


def enlarge(match: re.Match[str]) -> str:
    """Replaces "lakhs" with "crores", keeping its capitals.

    Args:
        match: The matched unit.

    Returns:
        "crores", "Crores" or "CRORES" to match the original.
    """
    word = match.group(0)
    if word.isupper():
        return "CRORES"
    return "Crores" if word[0].isupper() else "crores"


class Scale:
    """Changes the first stated unit of lakhs to crores.

    Attributes:
        name: The mutation's name, "scale".
    """

    name = "scale"

    def mutate(
        self, concepts: Sequence[values.Concept]
    ) -> Sequence[values.Concept]:
        """Multiplies one stated unit by a hundred in a copy.

        Args:
            concepts: The bundle's concepts, left unchanged.

        Returns:
            The concepts with the first body mention of lakhs, in the
            first concept that has one, changed to crores.

        Raises:
            groundwork.core.errors.Invalid: No body states lakhs.
        """
        for index, concept in enumerate(concepts):
            if not UNIT.search(concept.body):
                continue
            mutated = list(concepts)
            body = UNIT.sub(enlarge, concept.body, count=1)
            mutated[index] = dataclasses.replace(concept, body=body)
            return mutated
        raise errors.Invalid("no concept body states a unit of lakhs")
