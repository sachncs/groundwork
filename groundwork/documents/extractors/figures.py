# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Figures: model output read back into checked Figure values.

The gemini and bigquery extractors both receive JSON-shaped entries
from a model. This module turns them into figures and drops any entry
that breaks the Extractor contract: a figure must cite one of the
pages that were read and carry a label and the printed text.

Example:
    >>> entries = [{"label": "Profit before tax", "text": "1,200",
    ...             "page": 3, "heading": "Year ended 31.03.2026",
    ...             "unit": "in lakhs"},
    ...            {"label": "Made up", "text": "9", "page": 99}]
    >>> [figure.page for figure in parse(entries, [3])]
    [3]
"""

import json
from collections.abc import Iterable, Sequence

from groundwork.core import errors
from groundwork.core import values

KEY = "figures"


def decode(reply: str) -> list[object]:
    """Reads the figure entries from a model's JSON reply.

    Args:
        reply: The reply text, a JSON object with a "figures" list.

    Returns:
        The entries, not yet checked.

    Raises:
        groundwork.core.errors.Invalid: The reply is not JSON or has
            no figure list.
    """
    try:
        document = json.loads(reply)
    except json.JSONDecodeError as error:
        raise errors.Invalid(
            f"extractor reply is not JSON: {error}"
        ) from error
    entries = document.get(KEY) if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise errors.Invalid("extractor reply has no figure list")
    return entries


def text(entry: dict[object, object], field: str) -> str:
    """Reads one text field of an entry.

    Args:
        entry: The entry.
        field: The field's name.

    Returns:
        The field's text, stripped; empty when absent or not text.
    """
    node = entry.get(field)
    return node.strip() if isinstance(node, str) else ""


def parse(
    entries: Iterable[object], pages: Sequence[int]
) -> tuple[values.Figure, ...]:
    """Builds figures from entries, keeping only those that conform.

    Args:
        entries: The entries a model returned.
        pages: The pages that were read.

    Returns:
        The conforming figures, in page order.
    """
    found: list[values.Figure] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        page = entry.get("page")
        if isinstance(page, bool) or not isinstance(page, int):
            continue
        figure = values.Figure(
            label=text(entry, "label"),
            text=text(entry, "text"),
            page=page,
            heading=text(entry, "heading"),
            unit=text(entry, "unit"),
        )
        if figure.page in pages and figure.label and figure.text:
            found.append(figure)
    return tuple(sorted(found, key=lambda figure: figure.page))
