# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Validation: checking a bundle folder against the OKF rules.

validate walks a bundle and reports every problem it finds. Errors
break OKF: frontmatter that is not YAML, not a mapping or repeats a
key; a sub-folder index.md or a log.md with frontmatter; and log
headings that are not dates, newest first. Warnings are valid OKF
that deserves attention: broken links, a missing root index.md or
okf_version, an unknown status and timestamps that cannot be read.

Each problem carries a one-word code:

    errors:   syntax, mapping, duplicate, index, log, heading
    warnings: link, root, version, status, timestamp

Typical use:

    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.bundle import validation
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     [problem.code for problem in validation.validate(
    ...         pathlib.Path(folder))]
    ['root']
"""

import dataclasses
import enum
import pathlib
from collections.abc import Iterator, Mapping

from groundwork.bundle import bundle
from groundwork.bundle import frontmatter
from groundwork.bundle import links
from groundwork.bundle import log
from groundwork.bundle import okf
from groundwork.bundle import timestamps
from groundwork.core import errors


class Severity(enum.Enum):
    """How much a problem matters.

    Attributes:
        ERROR: The bundle breaks OKF.
        WARNING: The bundle is valid OKF but deserves attention.
    """

    ERROR = "error"
    WARNING = "warning"


@dataclasses.dataclass(frozen=True, slots=True)
class Problem:
    """One thing validation found wrong with a bundle.

    Attributes:
        path: The file, relative to the bundle root, such as
            "glossary/pat.md".
        code: The one-word code naming the rule broken.
        severity: Whether the problem is an error or a warning.
        message: A short explanation for people.
    """

    path: str
    code: str
    severity: Severity
    message: str


def error(path: str, code: str, message: str) -> Problem:
    """Makes an error problem.

    Args:
        path: The bundle-relative file.
        code: The rule's code.
        message: The explanation.

    Returns:
        The problem, with ERROR severity.
    """
    return Problem(path, code, Severity.ERROR, message)


def warning(path: str, code: str, message: str) -> Problem:
    """Makes a warning problem.

    Args:
        path: The bundle-relative file.
        code: The rule's code.
        message: The explanation.

    Returns:
        The problem, with WARNING severity.
    """
    return Problem(path, code, Severity.WARNING, message)


def validate(root: pathlib.Path) -> list[Problem]:
    """Checks a bundle folder against the OKF rules.

    Args:
        root: The bundle's root folder.

    Returns:
        Every problem found, ordered by file.
    """
    problems = []
    if not (root / bundle.INDEX).is_file():
        problems.append(warning(bundle.INDEX, "root", "no root index.md"))
    for file in sorted(root.rglob("*" + bundle.SUFFIX)):
        relative = file.relative_to(root)
        if bundle.ignored(relative) or not file.is_file():
            continue
        path = relative.as_posix()
        text = file.read_text(encoding="utf-8")
        if path == bundle.INDEX:
            problems.extend(home(path, text))
        elif file.name == bundle.INDEX:
            problems.extend(contents(path, text))
        elif file.name == bundle.LOG:
            problems.extend(history(path, text))
        else:
            problems.extend(concept(root, path, text))
    return problems


def header(
    path: str, text: str
) -> tuple[frontmatter.Header | None, str, list[Problem]]:
    """Parses a file's frontmatter, reporting why it cannot be read.

    Args:
        path: The bundle-relative file.
        text: The file's text.

    Returns:
        The header, or None when the file has none or it cannot be
        read; the body; and any problem with the frontmatter.
    """
    inner, body = frontmatter.split(text)
    if inner is None:
        return None, body, []
    try:
        return frontmatter.parse(inner), body, []
    except frontmatter.Duplicate as failure:
        found = error(path, "duplicate", str(failure))
    except frontmatter.Shape as failure:
        found = error(path, "mapping", str(failure))
    except errors.Invalid as failure:
        found = error(path, "syntax", str(failure))
    return None, body, [found]


def home(path: str, text: str) -> list[Problem]:
    """Checks the root index.md.

    Args:
        path: The bundle-relative file.
        text: The file's text.

    Returns:
        Problems with its frontmatter, or a warning when okf_version
        is missing or not quoted text.
    """
    parsed, _, problems = header(path, text)
    if problems:
        return problems
    version = parsed.fields.get("okf_version") if parsed else None
    if not isinstance(version, str) or not version:
        return [warning(path, "version", "okf_version is missing")]
    return []


def contents(path: str, text: str) -> list[Problem]:
    """Checks a sub-folder index.md, which must have no frontmatter.

    Args:
        path: The bundle-relative file.
        text: The file's text.

    Returns:
        An error when the file has frontmatter.
    """
    inner, _ = frontmatter.split(text)
    if inner is not None:
        return [error(path, "index", "sub-folder index has frontmatter")]
    return []


def history(path: str, text: str) -> list[Problem]:
    """Checks a log.md: no frontmatter, dated headings newest first.

    Args:
        path: The bundle-relative file.
        text: The file's text.

    Returns:
        An error for frontmatter and one for each bad heading.
    """
    problems = []
    inner, _ = frontmatter.split(text)
    if inner is not None:
        problems.append(error(path, "log", "log has frontmatter"))
    previous = None
    for number, heading in log.headings(text):
        date = log.day(heading)
        if date is None:
            message = f"line {number + 1}: {heading!r} is not YYYY-MM-DD"
            problems.append(error(path, "heading", message))
            continue
        if previous is not None and date >= previous:
            message = f"line {number + 1}: {heading} is not newest first"
            problems.append(error(path, "heading", message))
        previous = date
    return problems


def concept(root: pathlib.Path, path: str, text: str) -> list[Problem]:
    """Checks a Markdown file that may be a concept.

    Args:
        root: The bundle's root folder.
        path: The bundle-relative file.
        text: The file's text.

    Returns:
        Problems with its frontmatter and, when it is a concept, with
        its status, timestamps and links.
    """
    parsed, body, problems = header(path, text)
    if parsed is None:
        return problems
    fields = parsed.fields
    kind = fields.get("type")
    if not isinstance(kind, str) or not kind.strip():
        return problems
    status = fields.get("status")
    if not okf.absent(status) and status not in okf.STATUSES:
        problems.append(warning(path, "status", f"unknown status {status!r}"))
    for label, value in moments(fields):
        if timestamps.parse(value) is None:
            message = f"{label} {value!r} is not an RFC 3339 timestamp"
            problems.append(warning(path, "timestamp", message))
    identity = path[: -len(bundle.SUFFIX)]
    for target in links.paths(identity, body):
        if not exists(root, target):
            problems.append(warning(path, "link", f"broken link {target!r}"))
    return problems


def moments(fields: Mapping[str, object]) -> Iterator[tuple[str, object]]:
    """Yields each timestamp a concept's frontmatter records.

    Args:
        fields: The concept's parsed frontmatter.

    Yields:
        A label and the raw value, for generated.at, each verified
        event's at, and stale_after when present.
    """
    generated = fields.get("generated")
    if isinstance(generated, dict):
        yield "generated.at", generated.get("at")
    verified = fields.get("verified")
    entries = [verified] if isinstance(verified, dict) else verified
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                yield "verified.at", entry.get("at")
    lease = fields.get(okf.LEASE)
    if not okf.absent(lease):
        yield okf.LEASE, lease


def exists(root: pathlib.Path, target: str) -> bool:
    """Reports whether a resolved link target names a bundle file.

    Args:
        root: The bundle's root folder.
        target: The bundle path the link resolves to.

    Returns:
        True when a concept file, another file or a folder exists at
        that path inside the bundle; the root itself always exists.
    """
    parts = pathlib.PurePosixPath(target).parts
    if not parts:
        return True
    if ".." in parts:
        return False
    place = root.joinpath(*parts)
    return place.with_name(place.name + bundle.SUFFIX).is_file() or (
        place.exists()
    )
