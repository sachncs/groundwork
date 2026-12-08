# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Metamorphic relations: what must hold between related answers.

A relation needs no gold. It checks that related quantities agree,
such as quarters adding up to their year, so it rejects bad gold and
also catches a subject whose answers contradict one another. Each
family names its relations, and each relation reads named quantities:

* union: either == first + second - both (inclusion-exclusion).
* difference: only == first - both.
* parts: total == the sum of every other quantity.
* quarters: q1 + q2 + q3 + q4 == fy.
* trailing: ttm (the trailing twelve months at Q4) == fy.
* identity: pbt - tax + discontinued == pat; discontinued is zero
  when absent.
* top: top (the first-ranked value) == max (the largest value).

A relation whose quantities are not all present is skipped.

Example:
    >>> from groundwork.evaluation.families import metamorphic
    >>> metamorphic.check("identity", {"pbt": 10, "tax": 3, "pat": 7})
    ()
    >>> metamorphic.check("fiscal", {"q1": 1, "q2": 1, "q3": 1, "q4": 1,
    ...                              "fy": 5, "ttm": 5})
    ('quarters',)
"""

import math
import types
from collections.abc import Callable, Mapping

RELATIONS = types.MappingProxyType(
    {
        "sets": ("union", "difference"),
        "aggregate": ("parts",),
        "overlap": ("parts",),
        "identity": ("identity",),
        "ranking": ("top",),
        "fiscal": ("quarters", "trailing"),
        "retail": ("parts", "union"),
    }
)


def relations(family: str) -> tuple[str, ...]:
    """Names the relations a family's answers must satisfy.

    Args:
        family: The family's name.

    Returns:
        The relation names, empty for a family with none.
    """
    return RELATIONS.get(family, ())


def close(left: float, right: float, tolerance: float) -> bool:
    """Compares two quantities within a tolerance.

    Args:
        left: One side of the relation.
        right: The other side.
        tolerance: The allowed absolute difference.

    Returns:
        True when the sides agree.
    """
    return math.isclose(left, right, rel_tol=1e-12, abs_tol=tolerance)


def union(answers: Mapping[str, float], tolerance: float) -> bool | None:
    """Checks inclusion-exclusion for two sets.

    Args:
        answers: The counts "first", "second", "both" and "either".
        tolerance: The allowed absolute difference.

    Returns:
        Whether it holds, or None when a count is missing.
    """
    if not {"first", "second", "both", "either"} <= answers.keys():
        return None
    combined = answers["first"] + answers["second"] - answers["both"]
    return close(answers["either"], combined, tolerance)


def difference(answers: Mapping[str, float], tolerance: float) -> bool | None:
    """Checks that a difference removes exactly the intersection.

    Args:
        answers: The counts "first", "both" and "only".
        tolerance: The allowed absolute difference.

    Returns:
        Whether it holds, or None when a count is missing.
    """
    if not {"first", "both", "only"} <= answers.keys():
        return None
    remainder = answers["first"] - answers["both"]
    return close(answers["only"], remainder, tolerance)


def parts(answers: Mapping[str, float], tolerance: float) -> bool | None:
    """Checks that the parts add up to the total.

    Args:
        answers: "total" and every part under any other name.
        tolerance: The allowed absolute difference.

    Returns:
        Whether it holds, or None without a total and a part.
    """
    if "total" not in answers or len(answers) < 2:
        return None
    rest = math.fsum(v for k, v in answers.items() if k != "total")
    return close(answers["total"], rest, tolerance)


def quarters(answers: Mapping[str, float], tolerance: float) -> bool | None:
    """Checks that four quarters add up to their fiscal year.

    Args:
        answers: "q1" to "q4" and "fy".
        tolerance: The allowed absolute difference.

    Returns:
        Whether it holds, or None when a quantity is missing.
    """
    if not {"q1", "q2", "q3", "q4", "fy"} <= answers.keys():
        return None
    year = math.fsum(answers[f"q{index}"] for index in range(1, 5))
    return close(answers["fy"], year, tolerance)


def trailing(answers: Mapping[str, float], tolerance: float) -> bool | None:
    """Checks that the trailing twelve months at Q4 equal the year.

    Args:
        answers: "ttm" and "fy".
        tolerance: The allowed absolute difference.

    Returns:
        Whether it holds, or None when a quantity is missing.
    """
    if not {"ttm", "fy"} <= answers.keys():
        return None
    return close(answers["ttm"], answers["fy"], tolerance)


def identity(answers: Mapping[str, float], tolerance: float) -> bool | None:
    """Checks that PBT less tax, plus discontinued, is PAT.

    Args:
        answers: "pbt", "tax" and "pat", and "discontinued" when
            discontinued operations were reported.
        tolerance: The allowed absolute difference.

    Returns:
        Whether it holds, or None when a quantity is missing.
    """
    if not {"pbt", "tax", "pat"} <= answers.keys():
        return None
    after = answers["pbt"] - answers["tax"] + answers.get("discontinued", 0)
    return close(answers["pat"], after, tolerance)


def top(answers: Mapping[str, float], tolerance: float) -> bool | None:
    """Checks that the first-ranked value is the largest.

    Args:
        answers: "top" and "max".
        tolerance: The allowed absolute difference.

    Returns:
        Whether it holds, or None when a quantity is missing.
    """
    if not {"top", "max"} <= answers.keys():
        return None
    return close(answers["top"], answers["max"], tolerance)


CHECKS: Mapping[str, Callable[[Mapping[str, float], float], bool | None]]
CHECKS = types.MappingProxyType(
    {
        "union": union,
        "difference": difference,
        "parts": parts,
        "quarters": quarters,
        "trailing": trailing,
        "identity": identity,
        "top": top,
    }
)


def check(
    family: str, answers: Mapping[str, float], tolerance: float = 0.0
) -> tuple[str, ...]:
    """Finds the family's relations that a set of answers violates.

    Args:
        family: The family's name.
        answers: Named quantities, from gold or from a subject's
            answers to related questions.
        tolerance: The allowed absolute difference per relation.

    Returns:
        The names of the violated relations, in the family's order.
        Relations that cannot be evaluated are not reported.
    """
    return tuple(
        name
        for name in relations(family)
        if CHECKS[name](answers, tolerance) is False
    )
