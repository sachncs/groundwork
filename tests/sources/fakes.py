# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Fakes: stand-ins for the google-cloud objects the adapters call.

The google-cloud libraries name their methods with underscores, which
Groundwork code may not define. A Recorder's bound call method is
attached under the library's name with types.SimpleNamespace, so the
adapters can be driven without a cloud project.
"""

from typing import Any


class Recorder:
    """A callable that records its calls and returns a canned answer.

    Attributes:
        answer: What every call returns.
        calls: The positional and keyword arguments of each call.
    """

    def __init__(self, answer: Any) -> None:
        """Prepares the recorder.

        Args:
            answer: What every call returns.
        """
        self.answer = answer
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def call(self, *args: Any, **options: Any) -> Any:
        """Records one call.

        Args:
            *args: The positional arguments.
            **options: The keyword arguments.

        Returns:
            The canned answer.
        """
        self.calls.append((args, options))
        return self.answer


def create(kind: Any, *args: Any) -> Any:
    """Builds an instance of an untyped library class.

    The google-api-core exceptions and google-auth credentials carry
    no annotations, so calling them directly fails mypy --strict.

    Args:
        kind: The class.
        *args: Its constructor's arguments.

    Returns:
        The instance.
    """
    return kind(*args)
