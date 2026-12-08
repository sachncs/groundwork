# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Proposals: the kind of bundle edit that would fix a failure.

Evolve does not write fixes. For each classified failure it proposes
the kind of edit a person should make, and to which concepts. Before
any edit enters the bundle, lint checks that its text does not copy a
development question's wording, so the bundle never learns the test.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evolve import classify, proposals
    >>> proposal = proposals.propose(classify.Class.JOIN,
    ...                              ["sales/orders", "sales/customers"])
    >>> proposal.edit, proposal.targets
    ('link', ('sales/orders', 'sales/customers'))
    >>> question = values.Question(
    ...     name="q", text="Which customers ordered twice last month?",
    ...     family="f", judge="sets", gold=values.Gold("set", ()))
    >>> proposals.lint("Lists which customers ordered twice last month.",
    ...                [question])
    ('q',)
"""

import dataclasses
import re
import types
from collections.abc import Mapping, Sequence

from groundwork.core import values
from groundwork.evolve import classify

SPAN = 6
WORD = re.compile(r"[a-z0-9]+")

EDITS: Mapping[classify.Class, tuple[str, str]] = types.MappingProxyType(
    {
        classify.Class.RETRIEVAL: (
            "synonyms",
            "Add synonyms to {targets} so search finds them for this wording.",
        ),
        classify.Class.RANKING: (
            "description",
            "Sharpen the descriptions of {targets} so they outrank near"
            " misses.",
        ),
        classify.Class.JOIN: (
            "link",
            "Add or fix a link between {targets}, stating the join keys.",
        ),
        classify.Class.METRIC: (
            "metric",
            "Certify a metric over {targets} with required parameters and"
            " an attester.",
        ),
        classify.Class.COVERAGE: (
            "source",
            "Ask the data owner to configure the source behind {targets}.",
        ),
        classify.Class.AGENT: (
            "none",
            "Read the trajectory for {targets}; no bundle edit is proposed.",
        ),
    }
)


@dataclasses.dataclass(frozen=True, slots=True)
class Proposal:
    """A kind of bundle edit for a person to make.

    Attributes:
        edit: The kind of edit: "synonyms", "description", "link",
            "metric", "source" or "none".
        targets: The concept paths the edit touches.
        rationale: One sentence saying what to do and why.
    """

    edit: str
    targets: tuple[str, ...]
    rationale: str


def name(targets: Sequence[str]) -> str:
    """Names a list of concept paths in prose.

    Args:
        targets: The paths.

    Returns:
        The paths joined with commas and a final "and", or "the
        concepts involved" when there are none.
    """
    if not targets:
        return "the concepts involved"
    if len(targets) == 1:
        return targets[0]
    return ", ".join(targets[:-1]) + " and " + targets[-1]


def propose(cause: classify.Class, paths: Sequence[str]) -> Proposal:
    """Proposes the kind of edit that would fix a class of failure.

    Args:
        cause: The failure's class.
        paths: The concept paths involved, such as the gold tables.

    Returns:
        The proposal.
    """
    edit, template = EDITS[cause]
    targets = tuple(dict.fromkeys(paths))
    return Proposal(
        edit=edit,
        targets=targets,
        rationale=template.format(targets=name(targets)),
    )


def tokens(text: str) -> str:
    """Normalizes text to its lowercase words, space-separated.

    Args:
        text: Any text.

    Returns:
        The words, with a space on each side for whole-word matching.
    """
    return " " + " ".join(WORD.findall(text.lower())) + " "


def lint(text: str, questions: Sequence[values.Question]) -> tuple[str, ...]:
    """Flags the questions whose wording appears in concept text.

    A question's wording appears when the text holds the whole
    question, or any six consecutive words of it, ignoring case and
    punctuation.

    Args:
        text: Concept text: a title, description, tags or body.
        questions: The development questions.

    Returns:
        The names of the questions whose wording the text copies.
    """
    haystack = tokens(text)
    flagged: list[str] = []
    for question in questions:
        words = tokens(question.text).split()
        if not words:
            continue
        spans = range(max(len(words) - SPAN, 0) + 1)
        if any(
            tokens(" ".join(words[start : start + SPAN])) in haystack
            for start in spans
        ):
            flagged.append(question.name)
    return tuple(flagged)
