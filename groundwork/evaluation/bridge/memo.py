# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Memo: every model reply, kept on disk so a rerun asks nothing twice.

A Memo stands in front of a writer. Each reply is stored in a file
named by the SHA-256 of the model, the options that shape a reply
(such as its provider, temperature and thinking switch), the prompt
and the schema; asking the same again reads the file instead of the
model. A reply to anything else asked of the same model, such as a
turn of a conversation, is kept the same way through recall, by
everything that shapes it: there, the whole conversation and the
tools the model may call. A long run can so be stopped at any point
and started again, in as many chunks as needed, and only the prompts
not yet answered reach the model.

Replies are never shared between models: each model keeps its own
folder, every key holds the model's name, and a stored reply is
used only when the model it records is the one asked. A failed call
stores nothing, so it is asked again on the next run. A reply is
written to a temporary file first and then moved into place, so a
run stopped mid-write leaves no half reply behind.

For example:

    >>> import pathlib, tempfile
    >>> from groundwork.evaluation.bridge import memo
    >>> class Echo:
    ...     name = "echo"
    ...     def write(self, prompt, schema=None):
    ...         return prompt.upper()
    >>> with tempfile.TemporaryDirectory() as root:
    ...     cached = memo.Memo(Echo(), pathlib.Path(root), {"seed": 1})
    ...     first, second = cached.write("hi"), cached.write("hi")
    >>> first, second, cached.hits, cached.misses
    ('HI', 'HI', 1, 1)
"""

import hashlib
import json
import os
import pathlib
import re
from collections.abc import Callable, Mapping

from groundwork.core import seams

UNSAFE = re.compile(r"[^A-Za-z0-9.-]+")
SPREAD = 2


def folder(root: pathlib.Path, model: str) -> pathlib.Path:
    """Names the folder one model's replies are kept in.

    Args:
        root: The folder every model's replies are kept under.
        model: The model's name, such as "ollama_chat/local-x".

    Returns:
        A folder named by the model, its unsafe characters replaced,
        and the start of the hash of its exact name, so two names
        that read alike never share one.
    """
    digest = hashlib.sha256(model.encode("utf-8")).hexdigest()[:8]
    safe = UNSAFE.sub("-", model).strip("-")
    return root / f"{safe}-{digest}"


class Memo:
    """A writer that answers from disk what it was asked before.

    Attributes:
        writer: The model it asks when a reply is not kept.
        name: The model's name, the writer's own.
        root: The folder this model's replies are kept in.
        options: The settings that shape a reply, part of every key.
        hits: How many replies were read from disk.
        misses: How many replies the model wrote.
    """

    def __init__(
        self,
        writer: seams.Writer,
        root: pathlib.Path,
        options: Mapping[str, object],
    ) -> None:
        """Puts a store in front of a writer.

        Args:
            writer: The model.
            root: The folder every model's replies are kept under;
                this model's go in a folder of their own inside it.
            options: The settings that shape a reply, such as the
                provider, temperature and thinking switch; they must
                be JSON values.
        """
        self.writer = writer
        self.name = writer.name
        self.root = folder(root, writer.name)
        self.options = dict(options)
        self.hits = 0
        self.misses = 0

    def key(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Names the reply to one prompt.

        Args:
            prompt: The full prompt.
            schema: The JSON schema the reply must match, if any.

        Returns:
            The hexadecimal SHA-256 of the model, the options, the
            prompt and the schema.
        """
        return self.digest({"prompt": prompt, "schema": schema})

    def digest(self, content: Mapping[str, object]) -> str:
        """Names a reply by everything that shapes it.

        Args:
            content: What was asked, as JSON values; its keys must not
                be "model" or "options".

        Returns:
            The hexadecimal SHA-256 of the model, the options and the
            content, written as sorted, compact JSON.
        """
        whole = {"model": self.name, "options": self.options, **content}
        text = json.dumps(whole, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Answers a prompt from disk, or asks the model and keeps it.

        Args:
            prompt: The full prompt.
            schema: A JSON schema the reply must match, if any.

        Returns:
            The reply.

        Raises:
            groundwork.core.errors.Error: The model failed; nothing
                is kept.
        """
        return self.keep(
            self.key(prompt, schema),
            lambda: self.writer.write(prompt, schema),
        )

    def recall(
        self, content: Mapping[str, object], ask: Callable[[], str]
    ) -> str:
        """Answers anything asked of the model from disk, or asks it.

        Args:
            content: Everything that shapes the reply, as JSON values,
                such as a whole conversation and its tools.
            ask: Asks the model and returns its reply as text.

        Returns:
            The reply.

        Raises:
            groundwork.core.errors.Error: The model failed; nothing
                is kept.
        """
        return self.keep(self.digest(content), ask)

    def keep(self, name: str, ask: Callable[[], str]) -> str:
        """Reads a kept reply, or asks for it and keeps it.

        Args:
            name: The reply's key.
            ask: Asks the model and returns its reply.

        Returns:
            The reply.

        Raises:
            groundwork.core.errors.Error: The model failed; nothing
                is kept.
        """
        file = self.root / name[:SPREAD] / f"{name}.json"
        kept = self.read(file)
        if kept is not None:
            self.hits += 1
            return kept
        reply = ask()
        self.misses += 1
        file.parent.mkdir(parents=True, exist_ok=True)
        partial = file.with_suffix(f".{os.getpid()}.part")
        entry = {"model": self.name, "key": name, "reply": reply}
        partial.write_text(json.dumps(entry), encoding="utf-8")
        partial.replace(file)
        return reply

    def read(self, file: pathlib.Path) -> str | None:
        """Reads one kept reply, if it is this model's.

        Args:
            file: Where the reply would be kept.

        Returns:
            The reply; None when there is no file, it does not parse,
            or it records another model.
        """
        try:
            entry = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(entry, dict) or entry.get("model") != self.name:
            return None
        reply = entry.get("reply")
        return reply if isinstance(reply, str) else None
