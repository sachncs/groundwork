# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Extractor must honour."""

from collections.abc import Mapping, Sequence

from groundwork.core import seams
from groundwork.core import values


def verify(
    subject: seams.Extractor,
    document: values.Document,
    pages: Sequence[int],
    schema: Mapping[str, object],
) -> None:
    """Asserts that every figure carries its page and printed text.

    Args:
        subject: The extractor under test.
        document: A document the fake backend can read.
        pages: The pages to read.
        schema: The extraction schema.
    """
    assert isinstance(subject, seams.Extractor)
    figures = list(subject.extract(document, pages, schema))
    assert figures, "a readable document must yield figures"
    for figure in figures:
        assert figure.page in pages
        assert figure.text.strip()
        assert figure.label.strip()
