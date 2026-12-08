# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Bundle: the OKF folder that holds the concepts.

A Bundle reads every concept in its folder, writes concepts back
without disturbing what Groundwork does not model, publishes a set of
concepts together with fresh index.md files, and records what
happened in log.md. index.md and log.md are never concepts, and paths
that start with a dot are ignored.

Typical use:

    >>> import datetime
    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.bundle import bundle
    >>> from groundwork.core import values
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     shelf = bundle.Bundle(pathlib.Path(folder))
    ...     pat = values.Concept(
    ...         path="glossary/pat", kind="Reference", title="PAT"
    ...     )
    ...     shelf.publish([pat])
    ...     shelf.record("Published PAT.", datetime.date(2026, 12, 1))
    ...     [concept.title for concept in shelf.load()]
    ['PAT']
"""

import collections
import datetime
import pathlib
import posixpath
from collections.abc import Iterable

from groundwork.bundle import frontmatter
from groundwork.bundle import log
from groundwork.bundle import okf
from groundwork.core import errors
from groundwork.core import values

SUFFIX = ".md"
INDEX = "index.md"
LOG = "log.md"
RESERVED = frozenset((INDEX, LOG))
VERSION = 'okf_version: "0.3"\n'


def ignored(relative: pathlib.PurePath) -> bool:
    """Reports whether a bundle-relative path is outside OKF's view.

    Args:
        relative: A path relative to the bundle root.

    Returns:
        True when any part of the path starts with a dot.
    """
    return any(part.startswith(".") for part in relative.parts)


class Bundle:
    """The OKF folder of concepts, read and written in place.

    Attributes:
        root: The folder that holds the bundle's root index.md.
    """

    def __init__(self, root: pathlib.Path) -> None:
        """Opens the bundle at a folder; nothing is read yet.

        Args:
            root: The bundle's root folder.
        """
        self.root = root

    def file(self, path: str) -> pathlib.Path:
        """Finds the file that holds a concept.

        Args:
            path: The concept ID, such as "glossary/pat".

        Returns:
            The concept's Markdown file under the root.

        Raises:
            groundwork.core.errors.Invalid: The ID is empty, absolute,
                not normalized, leaves the bundle, is hidden by a dot,
                or names a reserved file.
        """
        relative = pathlib.PurePosixPath(path + SUFFIX)
        if (
            not path
            or path.startswith("/")
            or posixpath.normpath(path) != path
            or ".." in relative.parts
            or ignored(relative)
            or relative.name in RESERVED
        ):
            raise errors.Invalid(f"not a concept ID: {path!r}")
        return self.root.joinpath(*relative.parts)

    def load(self) -> list[values.Concept]:
        """Reads every concept in the bundle.

        Files that are not concepts, or whose frontmatter cannot be
        read, are skipped; validation reports them.

        Returns:
            The concepts, ordered by concept ID.
        """
        concepts = []
        for file in sorted(self.root.rglob("*" + SUFFIX)):
            relative = file.relative_to(self.root)
            if ignored(relative) or file.name in RESERVED:
                continue
            path = relative.as_posix()[: -len(SUFFIX)]
            try:
                concept = okf.decode(path, file.read_text(encoding="utf-8"))
            except errors.Invalid:
                continue
            if concept is not None:
                concepts.append(concept)
        return concepts

    def read(self, path: str) -> values.Concept:
        """Reads one concept.

        Args:
            path: The concept ID.

        Returns:
            The concept.

        Raises:
            groundwork.core.errors.Invalid: The ID is not valid, no
                such file exists, or the file is not a concept.
        """
        file = self.file(path)
        if not file.is_file():
            raise errors.Invalid(f"no concept at {path!r}")
        concept = okf.decode(path, file.read_text(encoding="utf-8"))
        if concept is None:
            raise errors.Invalid(f"{path!r} is not a concept")
        return concept

    def write(self, concept: values.Concept) -> pathlib.Path:
        """Writes one concept, keeping what it does not change.

        Unchanged keys keep their original text and unknown keys are
        written back verbatim, so the output is deterministic and a
        write of an unchanged concept leaves the file as it was.

        Args:
            concept: The concept to write.

        Returns:
            The file written. Missing folders are created.

        Raises:
            groundwork.core.errors.Invalid: The concept's path is not
                a valid concept ID.
        """
        file = self.file(concept.path)
        original = file.read_text(encoding="utf-8") if file.is_file() else None
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(
            okf.encode(concept, original), encoding="utf-8", newline="\n"
        )
        return file

    def publish(self, concepts: Iterable[values.Concept]) -> None:
        """Writes concepts, then regenerates every index.md.

        Args:
            concepts: The concepts to write.

        Raises:
            groundwork.core.errors.Invalid: A concept's path is not a
                valid concept ID.
        """
        for concept in concepts:
            self.write(concept)
        self.catalog(self.load())

    def catalog(self, concepts: Iterable[values.Concept]) -> None:
        """Writes an index.md in every folder that holds concepts.

        The root index keeps its frontmatter, or gains okf_version and
        a title when it has none. Sub-folder indexes have none.

        Args:
            concepts: Every concept in the bundle.
        """
        members: dict[str, list[values.Concept]] = collections.defaultdict(
            list
        )
        children: dict[str, set[str]] = collections.defaultdict(set)
        for concept in concepts:
            folder = posixpath.dirname(concept.path)
            members[folder].append(concept)
            while folder:
                parent = posixpath.dirname(folder)
                children[parent].add(folder)
                folder = parent
        for folder in sorted({"", *members, *children}):
            entries = listing(members[folder], children[folder])
            target = self.root.joinpath(*folder.split("/"), INDEX)
            if folder:
                text = f"# {posixpath.basename(folder)}\n\n{entries}"
            else:
                text = self.front() + entries
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")

    def front(self) -> str:
        """Writes the head of the root index, keeping its frontmatter.

        Returns:
            The fenced frontmatter and the title heading, followed by
            a blank line.
        """
        file = self.root / INDEX
        original = file.read_text(encoding="utf-8") if file.is_file() else ""
        inner, _ = frontmatter.split(original)
        if inner is None:
            inner = VERSION + frontmatter.dump({"title": self.root.name})
        try:
            title = okf.plain(frontmatter.parse(inner).fields.get("title"))
        except errors.Invalid:
            title = ""
        fence = frontmatter.FENCE
        return f"{fence}\n{inner}{fence}\n\n# {title or self.root.name}\n\n"

    def record(self, text: str, date: datetime.date) -> None:
        """Adds an entry to log.md under its date, newest date first.

        Args:
            text: The entry.
            date: The date it belongs to.
        """
        file = self.root / LOG
        original = file.read_text(encoding="utf-8") if file.is_file() else ""
        self.root.mkdir(parents=True, exist_ok=True)
        file.write_text(
            log.add(original, text, date), encoding="utf-8", newline="\n"
        )


def listing(concepts: list[values.Concept], folders: set[str]) -> str:
    """Writes the list of links an index.md holds.

    Args:
        concepts: The concepts directly in the folder.
        folders: The sub-folders that hold concepts.

    Returns:
        One bullet per concept, by ID, then one per sub-folder, by
        name, each a link relative to the folder.
    """
    lines = []
    for concept in sorted(concepts, key=lambda concept: concept.path):
        name = posixpath.basename(concept.path)
        label = escape(concept.title or name)
        line = f"- [{label}]({name}{SUFFIX})"
        if concept.description:
            line += ": " + " ".join(concept.description.split())
        lines.append(line)
    for folder in sorted(folders):
        name = posixpath.basename(folder)
        lines.append(f"- [{escape(name)}/]({name}/{INDEX})")
    return "".join(line + "\n" for line in lines)


def escape(label: str) -> str:
    """Escapes the brackets that would end a link's text early.

    Args:
        label: The link text.

    Returns:
        The text with square brackets backslash-escaped.
    """
    return label.replace("[", "\\[").replace("]", "\\]")
