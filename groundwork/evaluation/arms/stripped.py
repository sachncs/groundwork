# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
r"""Stripped: the same agent and tools over a bundle without meaning.

The stripped arm measures what the meaning layer adds. It runs the
same agent against the same Groundwork MCP server, so retrieval
mechanics are held equal, but the server it reaches serves a bundle
that strip produced: names, kinds, bindings, column names and types
and declared keys survive; descriptions, tags, glossary concepts,
metrics, inferred joins and prose do not.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.arms import stripped
    >>> orders = values.Concept(
    ...     path="sales/orders", kind="BigQuery Table", title="Orders",
    ...     description="One row per order.", tags=("purchases",),
    ...     body="Orders placed.\n\n| Column | Type | Key | Notes |\n"
    ...          "|---|---|---|---|\n| id | INT64 | yes | The id |\n")
    >>> term = values.Concept(path="glossary/pat", kind="Reference")
    >>> [bare] = stripped.strip([orders, term])
    >>> bare.description, bare.tags
    ('', ())
    >>> print(bare.body, end="")
    | Column | Type | Key |
    |---|---|---|
    | id | INT64 | yes |
"""

import dataclasses
from collections.abc import Callable, Mapping, Sequence

from groundwork.core import values
from groundwork.evaluation.arms import agent
from groundwork.retrieval import index

GLOSSARY = frozenset({"Reference"})
METRICS = frozenset({"Attested Computation", "Metric"})
JOINS = "x-groundwork-joins"
TYPES = frozenset({"type", "kind"})
HEADER = ("| Column | Type | Key |", "|---|---|---|")


def cells(line: str) -> list[str]:
    """Splits a Markdown table row into its trimmed cells.

    Args:
        line: The row.

    Returns:
        The cells, without the outer pipes.
    """
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def schema(body: str) -> list[tuple[str, str, str]]:
    """Reads the column tables of a concept body.

    A column table is a Markdown table whose header names a "Type"
    or "Kind" column. Its first cell names the column; a header cell
    holding "key" marks declared keys.

    Args:
        body: The Markdown body.

    Returns:
        Each column's name, type and key cell, in body order.
    """
    lines = body.splitlines()
    found: list[tuple[str, str, str]] = []
    for place, line in enumerate(lines[:-1]):
        if "|" not in line or not index.DIVIDER.match(lines[place + 1]):
            continue
        header = [cell.lower() for cell in cells(line)]
        kinds = [spot for spot, cell in enumerate(header) if cell in TYPES]
        if not kinds:
            continue
        keys = [spot for spot, cell in enumerate(header) if "key" in cell]
        for row in lines[place + 2 :]:
            if "|" not in row:
                break
            entry = cells(row) + [""] * len(header)
            key = entry[keys[0]] if keys else ""
            found.append((entry[0], entry[kinds[0]], key))
    return found


def declared(concept: values.Concept) -> list[Mapping[str, object]]:
    """Lists the joins a concept declares, leaving out inferred ones.

    Args:
        concept: The concept.

    Returns:
        The join mappings of x-groundwork-joins not marked inferred.
    """
    listed = concept.extensions.get(JOINS)
    joins = list(listed) if isinstance(listed, (list, tuple)) else []
    return [
        join
        for join in joins
        if isinstance(join, Mapping) and not join.get("inferred")
    ]


def bare(concept: values.Concept) -> values.Concept:
    """Strips one table concept down to its names, types and keys.

    The title becomes the bound asset's name, or the path's last part.
    The body becomes the column table followed by a link to each
    declared join's target, so the links stay what the body says.

    Args:
        concept: A concept that is neither glossary nor metric.

    Returns:
        The stripped copy.
    """
    joins = declared(concept)
    targets = tuple(
        dict.fromkeys(
            str(join["target"]) for join in joins if join.get("target")
        )
    )
    lines: list[str] = []
    columns = schema(concept.body)
    if columns:
        lines += HEADER
        lines += [
            f"| {name} | {kind} | {key} |" for name, kind, key in columns
        ]
    if targets:
        lines += [""] if lines else []
        lines += [f"- [{target}](/{target}.md)" for target in targets]
    extensions = dict(concept.extensions)
    if JOINS in extensions:
        extensions[JOINS] = joins
    name = concept.binding.name if concept.binding else ""
    return dataclasses.replace(
        concept,
        title=name or concept.path.rsplit("/", 1)[-1],
        description="",
        body="\n".join(lines) + "\n" if lines else "",
        tags=(),
        links=targets,
        extensions=extensions,
    )


def strip(concepts: Sequence[values.Concept]) -> list[values.Concept]:
    """Removes the meaning layer from a bundle, for publishing.

    Glossary concepts and metrics are dropped. Every other concept
    keeps its path, kind, binding, trust events, status, column names
    and types, declared keys and declared joins, and loses its
    description, tags, inferred joins and prose.

    Args:
        concepts: The full bundle's concepts, left unchanged.

    Returns:
        The stripped concepts, in the same order.
    """
    return [
        bare(concept)
        for concept in concepts
        if concept.kind not in GLOSSARY | METRICS
    ]


class Stripped:
    """The agent with the Groundwork tools over a stripped bundle.

    Attributes:
        name: The arm's name, "stripped".
        agent: The subject agent, the same one the full arm uses.
        endpoint: The URL of the MCP server serving the stripped
            bundle.
        tokens: Gives the server token for a principal's identity.
    """

    name = "stripped"

    def __init__(
        self,
        subject: agent.Agent,
        endpoint: str,
        tokens: Callable[[values.Principal], str],
    ) -> None:
        """Creates the arm.

        Args:
            subject: The subject agent.
            endpoint: The URL of the MCP server over the stripped
                bundle.
            tokens: Gives the server token for a principal's test
                identity.
        """
        self.agent = subject
        self.endpoint = endpoint
        self.tokens = tokens

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Answers a question as a principal through the bare bundle.

        Args:
            question: The question to answer.
            principal: The identity the question runs as.

        Returns:
            The answer, with every receipt and concept consulted.

        Raises:
            groundwork.core.errors.Error: The conversation failed.
        """
        token = self.tokens(principal)
        return self.agent.answer(question, self.endpoint, token)
