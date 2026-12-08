# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Log: the dated history kept in a bundle's log.md.

OKF's log.md has no frontmatter. Its entries sit under level-two
headings that each name one date, newest first. This module finds
those headings and adds entries without disturbing the rest.

Typical use:

    >>> import datetime
    >>> from groundwork.bundle import log
    >>> text = log.add("", "Published.", datetime.date(2026, 12, 1))
    >>> print(text, end="")
    # Log
    <BLANKLINE>
    ## 2026-12-01
    <BLANKLINE>
    - Published.
    >>> [day for _, day in log.headings(text)]
    ['2026-12-01']
"""

import datetime
import re

HEADING = re.compile(r"^##(?!#)\s*(.*?)\s*$")
TITLE = "# Log"


def headings(text: str) -> list[tuple[int, str]]:
    """Finds the level-two headings of a log.

    Args:
        text: The log's text.

    Returns:
        Each heading's line index and its text, in file order.
    """
    found = []
    for number, line in enumerate(text.splitlines()):
        match = HEADING.match(line)
        if match:
            found.append((number, match.group(1)))
    return found


def day(heading: str) -> datetime.date | None:
    """Reads the date a log heading names.

    Args:
        heading: The heading text after "##".

    Returns:
        The date, or None when the heading is not YYYY-MM-DD.
    """
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", heading):
        return None
    try:
        return datetime.date.fromisoformat(heading)
    except ValueError:
        return None


def add(text: str, entry: str, date: datetime.date) -> str:
    """Adds an entry under its date, keeping headings newest first.

    The entry joins the end of an existing section for the date, or
    a new section is placed before the first older date.

    Args:
        text: The log's current text, empty for a new log.
        entry: The entry; later lines are indented under the first.
        date: The date the entry belongs to.

    Returns:
        The log's new text, ending in a newline.
    """
    lines = text.splitlines() or [TITLE]
    bullet = "- " + entry.strip().replace("\n", "\n  ")
    marks = headings("\n".join(lines))
    stamp = date.isoformat()
    for index, (number, heading) in enumerate(marks):
        if heading == stamp:
            end = marks[index + 1][0] if index + 1 < len(marks) else len(lines)
            return join(insert(lines, number, end, bullet))
        known = day(heading)
        if known is not None and known < date:
            block = [f"## {stamp}", "", bullet, ""]
            return join(lines[:number] + block + lines[number:])
    while lines and not lines[-1].strip():
        lines.pop()
    return join(lines + ["", f"## {stamp}", "", bullet])


def insert(lines: list[str], start: int, end: int, bullet: str) -> list[str]:
    """Puts a bullet at the end of the section between two lines.

    Args:
        lines: The log's lines.
        start: The index of the section's heading.
        end: The index just past the section.
        bullet: The entry, already formatted as a bullet.

    Returns:
        The new lines, with one blank line kept after the bullet when
        another section follows.
    """
    last = end
    while last > start + 1 and not lines[last - 1].strip():
        last -= 1
    gap = [""] if last == start + 1 else []
    after = [""] if end < len(lines) else []
    return lines[:last] + gap + [bullet] + after + lines[end:]


def join(lines: list[str]) -> str:
    """Joins lines into log text.

    Args:
        lines: The lines, without newlines.

    Returns:
        The text, ending in exactly one newline.
    """
    return "\n".join(lines).rstrip("\n") + "\n"
