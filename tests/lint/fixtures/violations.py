"""Fixture: one breach of every lint rule; the lint tests expect each."""

import os

max_rows = 1
data = os.sep
WIDE = "...................................................................."


def _helper() -> None:
    pass


class Box:
    """A box."""

    @staticmethod
    def make() -> "Box":
        """Makes a box.

        Returns:
            A box.
        """
        return Box()

    @classmethod
    def count(cls) -> int:
        """Counts boxes.

        Returns:
            Zero.
        """
        return 0


def scale(value: int) -> int:
    """Scales a value, and this docstring line runs past the width limit.
    """
    if value < 0:
        raise ValueError("negative")
    return value


def long() -> int:
    """Runs too many statements.

    Returns:
        A total.
    """
    total = 0
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    total += 1
    return total
