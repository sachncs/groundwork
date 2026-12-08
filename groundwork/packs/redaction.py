# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Redaction: text a pack forbids never reaches a model.

A pack's sensitivity.yaml lists named patterns, such as a PAN or a
card number. A Redactor replaces every match with [redacted:<name>],
and a Writer wraps any seams.Writer so each prompt is redacted before
it is delegated. The composition root wraps every writer it builds,
so drafting prompts, query-history shapes and document pages are all
redacted at that one choke point; the build also redacts the concept
text it writes to the bundle.

Typical use:

    >>> from groundwork.packs import pack, redaction
    >>> redactor = redaction.Redactor(
    ...     [pack.Pattern("pan", "[A-Z]{5}[0-9]{4}[A-Z]")])
    >>> redactor.redact("Holder ABCDE1234F paid.")
    'Holder [redacted:pan] paid.'
    >>> class Echo:
    ...     name = "echo"
    ...     def write(self, prompt, schema=None):
    ...         return prompt
    >>> redaction.Writer(Echo(), redactor).write("PAN ABCDE1234F")
    'PAN [redacted:pan]'
"""

import re
from collections.abc import Mapping, Sequence

from groundwork.core import seams
from groundwork.packs import pack

MARK = "[redacted:{}]"


class Redactor:
    """Replaces the text a pack's patterns match.

    Attributes:
        patterns: Each pattern's name with its compiled expression,
            applied in order.
    """

    def __init__(self, patterns: Sequence[pack.Pattern] = ()) -> None:
        """Compiles the patterns.

        Args:
            patterns: The patterns, as the pack loader checked them.
        """
        self.patterns = tuple(
            (entry.name, re.compile(entry.regex)) for entry in patterns
        )

    @classmethod
    def gather(cls, packs: Sequence[pack.Pack]) -> "Redactor":
        """Builds the redactor for every loaded pack's patterns.

        Args:
            packs: The loaded packs.

        Returns:
            A redactor applying each pack's patterns, in pack order.
        """
        return cls(
            [entry for found in packs for entry in found.sensitivity.patterns]
        )

    def redact(self, text: str) -> str:
        """Replaces every match of every pattern.

        Args:
            text: Any text.

        Returns:
            The text with each match replaced by [redacted:<name>].
        """
        for name, expression in self.patterns:
            text = expression.sub(MARK.format(name), text)
        return text


class Writer:
    """A writer that redacts each prompt, then delegates.

    Attributes:
        writer: The writer prompts are delegated to.
        redactor: Redacts each prompt first.
        name: The delegate's model identifier.
    """

    def __init__(self, writer: seams.Writer, redactor: Redactor) -> None:
        """Wraps a writer.

        Args:
            writer: The writer prompts are delegated to.
            redactor: Redacts each prompt first.
        """
        self.writer = writer
        self.redactor = redactor
        self.name = writer.name

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Redacts the prompt, then has the delegate write.

        Args:
            prompt: The full prompt.
            schema: A JSON schema the response must match, if any.

        Returns:
            The delegate's response.
        """
        return self.writer.write(self.redactor.redact(prompt), schema)
