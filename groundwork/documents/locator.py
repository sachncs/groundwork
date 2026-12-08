# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The locator: finds the pages of a document worth extracting.

Extraction is paid per page, so the pipeline first locates the pages
that hold the statement, using only the text layer and the cues a
pack's locate.yaml declares. A page matches when it shows one header
cue and at least the minimum number of distinct label cues.

Example:
    >>> cues = {"headers": ["statement of profit and loss"],
    ...         "labels": ["profit before tax", "tax expense"],
    ...         "minimum": 2}
    >>> Locator(cues).pages(["Notes", "Statement of Profit and Loss"
    ...     " Profit before tax 10 Tax expense 2"])
    (2,)
"""

import dataclasses
import re
from collections.abc import Mapping, Sequence

from groundwork.core import errors

SPACE = re.compile(r"\s+")


def flatten(text: str) -> str:
    """Lowercases text and collapses its whitespace for matching.

    Args:
        text: Page text or a cue.

    Returns:
        The text in lower case with single spaces.
    """
    return SPACE.sub(" ", text).strip().lower()


def cues(rules: Mapping[str, object], key: str) -> tuple[str, ...]:
    """Reads one list of cues from the locate rules.

    Args:
        rules: The pack's locate rules.
        key: The list to read, such as "headers".

    Returns:
        The cues, flattened for matching.

    Raises:
        groundwork.core.errors.Invalid: The list is missing, empty
            or holds something other than text.
    """
    node = rules.get(key)
    if (
        not isinstance(node, list)
        or not node
        or not all(isinstance(cue, str) for cue in node)
    ):
        raise errors.Invalid(f"locate: {key} must be a list of text")
    return tuple(flatten(cue) for cue in node)


@dataclasses.dataclass(frozen=True)
class Locator:
    """Finds statement pages from their text layer.

    Attributes:
        cues: The pack's locate rules: "headers", the titles a page
            must show one of; "labels", the line labels it must show;
            and "minimum", how many distinct labels must appear.
    """

    cues: Mapping[str, object]

    def pages(self, texts: Sequence[str]) -> tuple[int, ...]:
        """Lists the pages that match the statement cues.

        Args:
            texts: The text layer of each page, in page order.

        Returns:
            The matching page numbers, starting at one.

        Raises:
            groundwork.core.errors.Invalid: The cues are malformed.
        """
        headers = cues(self.cues, "headers")
        labels = cues(self.cues, "labels")
        minimum = self.cues.get("minimum", 1)
        if not isinstance(minimum, int) or minimum < 1:
            raise errors.Invalid("locate: minimum must be a positive int")
        found: list[int] = []
        for number, text in enumerate(texts, start=1):
            page = flatten(text)
            if not any(header in page for header in headers):
                continue
            if sum(label in page for label in labels) >= minimum:
                found.append(number)
        return tuple(found)
