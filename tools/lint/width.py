# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Lint: docstrings and whole-line comments stay within 72 columns.

Code lines may run to 79 columns, but flowing text reads best narrower,
so docstring lines and comment-only lines are held to 72.

Load it in .pylintrc with load-plugins=tools.lint.width.
"""

import tokenize

from astroid import nodes
from pylint import checkers
from pylint import lint

LIMIT = 72


class Width(checkers.BaseTokenChecker):
    """Flags docstring and comment lines wider than 72 columns.

    Attributes:
        name: The checker's name in pylint output.
        msgs: The messages this checker can emit.
    """

    name = "width"
    msgs = {
        "C9201": (
            "Docstring or comment line is %d columns; the limit is 72",
            "text-too-wide",
            "Flowing text in docstrings and comments must fit 72 columns.",
        ),
    }

    def process_tokens(self, tokens: list[tokenize.TokenInfo]) -> None:
        """Checks comments and string literals that start a statement.

        Args:
            tokens: The module's tokens.
        """
        previous = tokenize.NEWLINE
        for token in tokens:
            if (
                token.type == tokenize.COMMENT
                and not token.line[: token.start[1]].strip()
            ):
                self.measure(token.line, token.start[0])
            if token.type == tokenize.STRING and previous in (
                tokenize.NEWLINE,
                tokenize.INDENT,
                tokenize.DEDENT,
                tokenize.NL,
            ):
                if token.string.lstrip("rbuRBU").startswith(('"""', "'''")):
                    lines = token.string.splitlines()
                    indent = token.start[1]
                    for offset, line in enumerate(lines):
                        width = len(line) + (indent if offset == 0 else 0)
                        if width > LIMIT:
                            self.add_message(
                                "text-too-wide",
                                line=token.start[0] + offset,
                                args=(width,),
                            )
            if token.type not in (tokenize.COMMENT, tokenize.NL):
                previous = token.type

    def measure(self, line: str, number: int) -> None:
        """Flags one physical line when it is too wide.

        Args:
            line: The physical line, with its newline.
            number: The line number, starting at one.
        """
        width = len(line.rstrip("\n"))
        if width > LIMIT:
            self.add_message("text-too-wide", line=number, args=(width,))

    def visit_module(self, node: nodes.Module) -> None:
        """Accepts module visits; the work happens on tokens.

        Args:
            node: The module being visited.
        """
        del node  # Unused: the checker works on tokens.


def register(linter: lint.PyLinter) -> None:
    """Registers the checker with pylint.

    Args:
        linter: The running pylint instance.
    """
    linter.register_checker(Width(linter))
