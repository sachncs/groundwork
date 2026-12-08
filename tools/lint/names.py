# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Lint: one-word names outside Python code.

Pylint checks identifiers. This script checks what pylint cannot see:
directory and file names, and the keys of the project's YAML files.
Run it from the repository root:

    python -m tools.lint.names

It prints each violation and exits non-zero when there is any.
"""

import pathlib
import re
import sys
from collections.abc import Iterator

import yaml

WORD = re.compile(r"^[a-z]+$")
BANNED = frozenset(
    "data info item items object thing stuff manager handler helper"
    " util utils misc common base impl process do perform temp tmp"
    " foo bar".split()
)
EXEMPT = frozenset(
    {
        "README.md",
        "NOTICE",
        "LICENSE",
        "Dockerfile",
        "pyproject.toml",
        "uv.lock",
        "__init__.py",
        "__main__.py",
        "conftest.py",
    }
)
SKIPPED = frozenset(
    {".git", ".venv", "plan", "__pycache__", ".mypy_cache", ".pytest_cache"}
)
ROOTS = ("groundwork", "tests", "tools", "packs", "questions", "docs")


def stem(path: pathlib.Path) -> str:
    """Returns the part of a file name that must be one word.

    Args:
        path: A file path.

    Returns:
        The name without its suffixes.
    """
    return path.name.split(".")[0]


def paths(root: pathlib.Path) -> Iterator[pathlib.Path]:
    """Yields every file and directory to check under the roots.

    Args:
        root: The repository root.

    Yields:
        Paths below the checked roots, skipping caches and the plan.
    """
    for name in ROOTS:
        folder = root / name
        if not folder.exists():
            continue
        yield folder
        for path in folder.rglob("*"):
            if SKIPPED.intersection(path.parts) or path.name.startswith("."):
                continue
            yield path


def keys(node: object, trail: str) -> Iterator[str]:
    """Yields the dotted path of every mapping key in a YAML document.

    Args:
        node: A parsed YAML node.
        trail: The dotted path of the node.

    Yields:
        The dotted path of each key, ending in the key itself.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{trail}.{key}" if trail else str(key)
            yield here
            yield from keys(value, here)
    elif isinstance(node, list):
        for value in node:
            yield from keys(value, trail)


def violations(root: pathlib.Path) -> Iterator[str]:
    """Yields a message for each name that breaks the convention.

    Args:
        root: The repository root.

    Yields:
        One message per violation.
    """
    for path in paths(root):
        if path.name in EXEMPT:
            continue
        word = stem(path)
        if not WORD.match(word) or word in BANNED:
            yield f"{path.relative_to(root)}: name '{word}' is not one word"
        if path.suffix in (".yaml", ".yml") and path.is_file():
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            for trail in keys(document, ""):
                key = trail.rsplit(".", 1)[-1]
                if not WORD.match(key) or key in BANNED:
                    yield f"{path.relative_to(root)}: key '{trail}'"


def main() -> int:
    """Checks the repository and reports violations.

    Returns:
        The process exit status: zero when every name is one word.
    """
    found = list(violations(pathlib.Path.cwd()))
    for message in found:
        print(message)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
