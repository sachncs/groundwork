# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Lint: no staticmethod, and classmethod only for constructors.

A static method is a module-level function in disguise, so it is
banned. A class method is allowed only as a named constructor, which
this checker recognizes by a return statement that calls cls.

Load it in .pylintrc with load-plugins=tools.lint.decorators.
"""

from astroid import nodes
from pylint import checkers
from pylint import lint


def calls(node: nodes.FunctionDef) -> bool:
    """Reports whether a function returns a call of its first argument.

    Args:
        node: A class method definition.

    Returns:
        True when some return statement calls cls(...).
    """
    for statement in node.nodes_of_class(nodes.Return):
        value = statement.value
        if isinstance(value, nodes.Call) and isinstance(
            value.func, nodes.Name
        ):
            if value.func.name == "cls":
                return True
    return False


class Decorators(checkers.BaseChecker):
    """Flags staticmethod, and classmethod that construct nothing.

    Attributes:
        name: The checker's name in pylint output.
        msgs: The messages this checker can emit.
    """

    name = "decorators"
    msgs = {
        "C9101": (
            "staticmethod is banned; write a module-level function",
            "staticmethod-used",
            "Static methods hide module functions inside classes.",
        ),
        "C9102": (
            "classmethod is allowed only as a named constructor",
            "classmethod-not-constructor",
            "A class method must return cls(...).",
        ),
    }

    def visit_functiondef(self, node: nodes.FunctionDef) -> None:
        """Checks the decorators of one function definition.

        Args:
            node: The function definition being visited.
        """
        decorators = node.decorators.nodes if node.decorators else []
        names = {
            decorator.name
            for decorator in decorators
            if isinstance(decorator, nodes.Name)
        }
        if "staticmethod" in names:
            self.add_message("staticmethod-used", node=node)
        if "classmethod" in names and not calls(node):
            self.add_message("classmethod-not-constructor", node=node)


def register(linter: lint.PyLinter) -> None:
    """Registers the checker with pylint.

    Args:
        linter: The running pylint instance.
    """
    linter.register_checker(Decorators(linter))
