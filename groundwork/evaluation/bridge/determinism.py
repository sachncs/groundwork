# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Determinism: how often a model gives the same reply twice.

A solving run trusts that a kept reply is the reply the model would
give again, at the same settings; a memo is only honest if it is.
This checks it. A Sample stands in front of the run's writer, passes
every prompt on, and keeps a fair random sample of the distinct
prompts with the replies they got, at most a set number, drawn
with a seed. After the run, repeat asks the model each sampled
prompt afresh, past any memo, and counts the replies that are
identical, character for character, to the first.

A model that fails when asked again is counted apart: a failure is
neither the same reply nor a different one. Nothing asked again is
kept, so the check never changes what a later run reads.

For example:

    >>> from groundwork.evaluation.bridge import determinism
    >>> class Echo:
    ...     name = "echo"
    ...     def write(self, prompt, schema=None):
    ...         return prompt.upper()
    >>> sample = determinism.Sample(Echo(), size=2, seed=7)
    >>> [sample.write(text) for text in ("a", "b", "a", "c")]
    ['A', 'B', 'A', 'C']
    >>> found = sample.repeat(Echo())
    >>> found.asked, found.identical, found.fraction()
    (2, 2, 1.0)
"""

import dataclasses
import hashlib
import random
from collections.abc import Mapping

from groundwork.core import errors
from groundwork.core import seams

Asked = tuple[str, Mapping[str, object] | None, str]


@dataclasses.dataclass(frozen=True, slots=True)
class Determinism:
    """What asking a sample of prompts again found.

    Attributes:
        asked: How many prompts were asked again.
        identical: How many got the very reply they got first.
        failed: How many the model failed to answer again.
    """

    asked: int = 0
    identical: int = 0
    failed: int = 0

    def fraction(self) -> float | None:
        """Measures the share of replies the model gave again.

        Returns:
            Identical replies over the prompts answered again; None
            when none was.
        """
        answered = self.asked - self.failed
        return self.identical / answered if answered else None


class Sample:
    """A writer that passes each prompt on and keeps a fair sample.

    The sample is a reservoir: every distinct prompt the run asks
    has the same chance of being in it, however long the run is, and
    it never holds more than its size.

    Attributes:
        writer: The writer every prompt is passed to.
        name: The writer's name.
        size: The most prompts kept.
        chance: The seeded source of every draw.
        seen: A digest of each distinct prompt asked so far.
        kept: Each sampled prompt, its schema and its first reply.
    """

    def __init__(self, writer: seams.Writer, size: int, seed: int) -> None:
        """Puts a sample in front of a writer.

        Args:
            writer: The writer the run asks.
            size: The most prompts kept; zero keeps none.
            seed: The seed of every draw.

        Raises:
            groundwork.core.errors.Invalid: The size is negative.
        """
        if size < 0:
            raise errors.Invalid(f"a sample cannot hold {size} prompts")
        self.writer = writer
        self.name = writer.name
        self.size = size
        self.chance = random.Random(seed)
        self.seen: set[bytes] = set()
        self.kept: list[Asked] = []

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Passes a prompt on, and may keep it with its reply.

        Args:
            prompt: The full prompt.
            schema: A JSON schema the reply must match, if any.

        Returns:
            The writer's reply.

        Raises:
            groundwork.core.errors.Error: The writer failed; nothing
                is kept.
        """
        reply = self.writer.write(prompt, schema)
        digest = hashlib.sha256(prompt.encode("utf-8")).digest()
        if self.size and digest not in self.seen:
            self.seen.add(digest)
            place = len(self.seen) - 1
            if len(self.kept) < self.size:
                self.kept.append((prompt, schema, reply))
            else:
                slot = self.chance.randrange(place + 1)
                if slot < self.size:
                    self.kept[slot] = (prompt, schema, reply)
        return reply

    def repeat(self, model: seams.Writer) -> Determinism:
        """Asks the model each sampled prompt again and compares.

        Args:
            model: The model itself, not behind a memo, so that
                every prompt reaches it.

        Returns:
            How many were asked, how many replies were identical to
            the first, and how many failed.
        """
        identical = failed = 0
        for prompt, schema, reply in self.kept:
            try:
                again = model.write(prompt, schema)
            except errors.Error:
                failed += 1
                continue
            identical += again == reply
        return Determinism(len(self.kept), identical, failed)
