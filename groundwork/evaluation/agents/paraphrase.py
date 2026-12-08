# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Paraphrase: rewordings of a question that code admits or rejects.

A paraphraser asks its writer to reword a generated question, so the
harness tests the meaning layer rather than one template's phrasing.
The writer only proposes words. Code keeps a variant only when:

* every protected term, the entity names, periods, numbers and units
  the template filled, appears in it verbatim;
* it states no number, digit run or number word the original does
  not; and
* it differs from the original and from every variant kept before.

A kept variant is the original question with new text and a name
suffix; its gold, judge, expectation and split are unchanged. Every
rejected variant is counted with its reason, never dropped silently.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.agents import paraphrase
    >>> class Writer:
    ...     name = "gemini-x"
    ...     def write(self, prompt, schema=None):
    ...         return ('{"variants": ["For Acme in FY2025, what was'
    ...                 ' PAT?", "What was PAT for Acme in FY2026?"]}')
    >>> question = values.Question(
    ...     name="needle-7-0", text="What was PAT for Acme in FY2025?",
    ...     family="needle", judge="number",
    ...     gold=values.Gold(kind="number", value=3.0))
    >>> found = paraphrase.Paraphraser(Writer()).variants(
    ...     question, 2, ("Acme", "FY2025"))
    >>> [variant.name for variant in found.kept]
    ['needle-7-0-p1']
    >>> [rejection.reason for rejection in found.rejected]
    ['drops FY2025']
"""

import dataclasses
import json
import re
from collections.abc import Sequence

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation.agents import reply

DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
WORDS = re.compile(r"[a-z]+")
NUMERALS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve"
    " thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
    " thirty forty fifty sixty seventy eighty ninety hundred thousand"
    " million millions billion billions lakh lakhs crore crores dozen"
    " half double twice triple percent".split()
)
SUFFIX = "p"
TAG = "paraphrase"
SCHEMA = {
    "type": "object",
    "properties": {
        "variants": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["variants"],
}
PROMPT = """\
Reword the question below {count} different ways, as different people
would ask it. Keep its meaning exactly. Copy each of these terms
verbatim, with the same spelling and capitals: {terms}. Add no number,
date, period, unit or condition the question does not state.

Question: {text}

Answer as JSON: {{"variants": ["...", "..."]}}
"""


@dataclasses.dataclass(frozen=True, slots=True)
class Rejection:
    """One variant code refused, and why.

    Attributes:
        question: The name of the question it rewords.
        text: The variant as written.
        reason: Why it was refused, for people.
    """

    question: str
    text: str
    reason: str


@dataclasses.dataclass(frozen=True, slots=True)
class Variants:
    """The variants of one question that code kept and refused.

    Attributes:
        kept: The admitted variants, as questions.
        rejected: Every refused variant with its reason.
    """

    kept: tuple[values.Question, ...] = ()
    rejected: tuple[Rejection, ...] = ()


def digits(text: str) -> frozenset[str]:
    """Reads every run of digits in text, commas dropped.

    Digits glued to letters count too, so a new year in "FY2026" is
    a new number.

    Args:
        text: Any text.

    Returns:
        The digit runs, such as "2025" or "1200.5".
    """
    return frozenset(found.replace(",", "") for found in DIGITS.findall(text))


def numerals(text: str) -> frozenset[str]:
    """Reads the number words in text, such as "two" or "crores".

    Args:
        text: Any text.

    Returns:
        The number words, in lower case.
    """
    return frozenset(WORDS.findall(text.lower())) & NUMERALS


def plain(text: str) -> str:
    """Reduces text to its lower-case words, for comparison.

    Args:
        text: Any text.

    Returns:
        The words joined by single spaces.
    """
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def judge(
    original: str, variant: str, terms: Sequence[str], seen: Sequence[str]
) -> str | None:
    """Decides whether one variant may stand for the original.

    Args:
        original: The question's text.
        variant: The proposed rewording.
        terms: The protected terms, each required verbatim.
        seen: The variants already kept.

    Returns:
        None when the variant is admitted, or the reason it is not.
    """
    if not variant.strip():
        return "is empty"
    for term in terms:
        if term and term not in variant:
            return f"drops {term}"
    added = sorted(digits(variant) - digits(original))
    added += sorted(numerals(variant) - numerals(original))
    if added:
        return "adds " + ", ".join(added)
    if plain(variant) == plain(original):
        return "repeats the original"
    if plain(variant) in {plain(text) for text in seen}:
        return "repeats another variant"
    return None


def listed(text: str) -> list[str]:
    """Reads the proposed variants out of a writer's reply.

    Args:
        text: The reply.

    Returns:
        The proposed variants, in order.

    Raises:
        groundwork.core.errors.Invalid: The reply is not a JSON
            object with a list of texts under "variants".
    """
    found = reply.read(text).get("variants")
    if not isinstance(found, list) or not all(
        isinstance(entry, str) for entry in found
    ):
        raise errors.Invalid('"variants" is not a list of texts')
    return [str(entry) for entry in found]


class Paraphraser:
    """Rewords questions through a writer and admits what code checks.

    Attributes:
        writer: The model that proposes the rewordings.
    """

    def __init__(self, writer: seams.Writer) -> None:
        """Chooses the writer.

        Args:
            writer: The model that proposes the rewordings.
        """
        self.writer = writer

    def variants(
        self,
        question: values.Question,
        count: int,
        terms: Sequence[str] = (),
    ) -> Variants:
        """Asks for rewordings of a question and checks each.

        The writer is called once. Its words are never trusted: each
        variant is kept only when judge admits it, and every other
        one, or a malformed reply, is counted as a rejection.

        Args:
            question: The question to reword.
            count: How many rewordings to ask for.
            terms: The protected terms the template filled; each
                the question states must appear verbatim.

        Returns:
            The kept variants, named "<name>-p<n>", and the rejected.
        """
        if count < 1:
            return Variants()
        protected = tuple(
            dict.fromkeys(t for t in terms if t and t in question.text)
        )
        prompt = PROMPT.format(
            count=count,
            terms=json.dumps(list(protected), ensure_ascii=False),
            text=question.text,
        )
        try:
            proposed = listed(self.writer.write(prompt, SCHEMA))
        except errors.Invalid as error:
            return Variants(
                rejected=(Rejection(question.name, "", f"malformed: {error}"),)
            )
        kept: list[values.Question] = []
        rejected: list[Rejection] = []
        seen: list[str] = []
        for text in proposed:
            reason = judge(question.text, text, protected, seen)
            if reason is None and len(kept) == count:
                reason = f"exceeds the {count} asked for"
            if reason is not None:
                rejected.append(Rejection(question.name, text, reason))
                continue
            seen.append(text)
            kept.append(
                dataclasses.replace(
                    question,
                    name=f"{question.name}-{SUFFIX}{len(kept) + 1}",
                    text=text.strip(),
                    tags=tuple(dict.fromkeys((*question.tags, TAG))),
                )
            )
        return Variants(tuple(kept), tuple(rejected))
