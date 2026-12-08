# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Lint: every Python file starts with the license header.

The header is one line, kept in HEADER so a license change is a
one-line edit here and a mechanical rewrite of the first lines.

Load it in .pylintrc with load-plugins=tools.lint.license.
"""

from astroid import nodes
from pylint import checkers
from pylint import lint

HEADER = (
    "# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT"
)


class License(checkers.BaseRawFileChecker):
    """Flags files whose first line is not the license header.

    Attributes:
        name: The checker's name in pylint output.
        msgs: The messages this checker can emit.
    """

    name = "license"
    msgs = {
        "C9301": (
            "First line must be the license header",
            "license-missing",
            "Every file starts with the project license header.",
        ),
    }

    def process_module(self, node: nodes.Module) -> None:
        """Checks the first line of one module.

        Args:
            node: The module being checked.
        """
        with node.stream() as stream:
            first = stream.readline().decode("utf-8").rstrip("\n")
        if first != HEADER:
            self.add_message("license-missing", line=1)


def register(linter: lint.PyLinter) -> None:
    """Registers the checker with pylint.

    Args:
        linter: The running pylint instance.
    """
    linter.register_checker(License(linter))
