# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Suites: the judges, adversaries and mutations a pack asks for.

A pack's evaluation files name the judges that score its questions
and describe its domain's attacks and defects in words. A suite is
what the harness can actually run from them, checked against what the
code provides, so a misspelt name fails loudly instead of quietly
leaving a judge out.

* Every judge entry's name must be a judge the code provides.
* An adversary or mutation entry is run by the code piece its "by"
  key names, which must exist. An entry without "by" describes a
  domain probe or defect no code realizes yet; it is left out.

For example:

    >>> from groundwork.evaluation import suites
    >>> entries = [{"name": "rescale", "by": "scale"}, {"name": "owners"}]
    >>> suites.pick(entries, {"scale", "join"}, "mutations.yaml", "by")
    ('scale',)

Typical use, with the pack loaded and the code's names gathered:

    suite = suites.select(finance, suites.Suite(judges=..., ...))
"""

import dataclasses
from collections.abc import Collection, Mapping, Sequence

from groundwork.core import errors
from groundwork.packs import pack as packs

BY = "by"


@dataclasses.dataclass(frozen=True, slots=True)
class Suite:
    """The names of the judges, adversaries and mutations to run.

    Attributes:
        judges: Judge names, as questions refer to them.
        adversaries: Adversary names.
        mutations: Mutation names.
    """

    judges: tuple[str, ...] = ()
    adversaries: tuple[str, ...] = ()
    mutations: tuple[str, ...] = ()


def pick(
    entries: Sequence[Mapping[str, object]],
    available: Collection[str],
    where: str,
    key: str,
) -> tuple[str, ...]:
    """Picks the code names one evaluation file asks for.

    Args:
        entries: The file's entries, as the pack loaded them.
        available: The names the code provides.
        where: The file, for messages.
        key: The entry key that names the code piece: "name" for
            judges, BY for adversaries and mutations.

    Returns:
        The names, once each, in file order. Entries without the key
        are left out.

    Raises:
        groundwork.core.errors.Invalid: An entry names something the
            code does not provide.
    """
    chosen: list[str] = []
    for entry in entries:
        if key not in entry:
            continue
        name, label = entry[key], entry.get("name")
        if not isinstance(name, str) or name not in available:
            raise errors.Invalid(
                f"{where}: unknown name {name!r} in {label!r};"
                f" expected one of {sorted(available)}"
            )
        chosen.append(name)
    return tuple(dict.fromkeys(chosen))


def select(pack: packs.Pack, available: Suite) -> Suite:
    """Picks what a pack's evaluation files ask the harness to run.

    Args:
        pack: The loaded pack.
        available: Everything the code provides.

    Returns:
        The pack's judges, adversaries and mutations, each named once
        in file order.

    Raises:
        groundwork.core.errors.Invalid: A judge name, or the code
            piece an adversary or mutation names, is unknown.
    """
    folder = f"{pack.name}/evaluation"
    rules = pack.evaluation
    return Suite(
        judges=pick(
            rules.judges, available.judges, f"{folder}/judges.yaml", "name"
        ),
        adversaries=pick(
            rules.adversaries,
            available.adversaries,
            f"{folder}/adversaries.yaml",
            BY,
        ),
        mutations=pick(
            rules.mutations,
            available.mutations,
            f"{folder}/mutations.yaml",
            BY,
        ),
    )
