# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Fakes: in-memory stand-ins for BigQuery and a language model."""

import json
import pathlib
from collections.abc import Mapping, Sequence

from groundwork.core import values
from groundwork.documents import ledger
from groundwork.packs import pack

FINANCE = pathlib.Path(__file__).resolve().parents[2] / "packs" / "finance"


def kind() -> pack.Kind:
    """Loads the finance pack's statement rules.

    Returns:
        The statement document kind.
    """
    return pack.Pack.load(FINANCE).documents["statement"]


class Memory:
    """A ledger client that keeps tables in memory.

    Attributes:
        tables: The rows inserted into each table.
        statements: Every statement queried, in order.
        rejections: What insert reports; non-empty makes it fail.
    """

    def __init__(self) -> None:
        """Creates an empty ledger."""
        self.tables: dict[str, list[dict[str, object]]] = {}
        self.statements: list[str] = []
        self.rejections: list[object] = []

    def query(
        self, statement: str, parameters: Mapping[str, object]
    ) -> list[dict[str, object]]:
        """Answers the ledger's own statements from memory.

        Args:
            statement: The SQL.
            parameters: The parameters.

        Returns:
            The rows the statement would return.
        """
        self.statements.append(statement)
        if statement == ledger.SEEN:
            found = [
                row
                for row in self.tables.get("ledger.documents", [])
                if row["document"] == parameters["document"]
                and row["extractor"]
                == {"name": parameters["extractor"], "version": ""}
                and row["status"] in ("loaded", "unlocated", "empty")
            ]
            return [{"found": len(found)}]
        if statement == ledger.GAPS:
            latest: dict[tuple[object, object], dict[str, object]] = {}
            for row in self.tables.get("ledger.documents", []):
                name = row["extractor"]
                assert isinstance(name, dict)
                latest[(row["document"], name["name"])] = {
                    "document": row["document"],
                    "uri": row["uri"],
                    "extractor": name["name"],
                    "status": row["status"],
                }
            return [
                row
                for key, row in sorted(latest.items(), key=str)
                if row["status"] != "loaded"
            ]
        if statement == ledger.REPLACE:
            kept = [
                row
                for row in self.tables.get("ledger.facts", [])
                if (row["document"], row["extractor"])
                != (parameters["document"], parameters["extractor"])
            ]
            self.tables["ledger.facts"] = kept + json.loads(
                str(parameters["rows"])
            )
            return []
        if statement == ledger.EARLIER:
            return [
                row
                for row in self.tables.get("ledger.facts", [])
                if row["entity"] == parameters["entity"]
                and row["basis"] == parameters["basis"]
                and row["status"] == "validated"
            ]
        return []

    def insert(
        self, table: str, rows: Sequence[Mapping[str, object]]
    ) -> list[object]:
        """Appends rows unless rejections are set.

        Args:
            table: The table.
            rows: The rows.

        Returns:
            The rejections, empty when the rows were kept.
        """
        if self.rejections:
            return list(self.rejections)
        self.tables.setdefault(table, []).extend(dict(row) for row in rows)
        return []


class Violations(Memory):
    """A ledger whose checks.sql queries return chosen violations.

    Attributes:
        violations: The rows returned for a query holding each cue.
        parameters: The parameters of every query, in order.
    """

    def __init__(
        self, violations: Mapping[str, Sequence[Mapping[str, object]]]
    ) -> None:
        """Creates the ledger.

        Args:
            violations: The rows to return for a query holding each
                cue, such as "line = 'owners'".
        """
        super().__init__()
        self.violations = dict(violations)
        self.parameters: list[Mapping[str, object]] = []

    def query(
        self, statement: str, parameters: Mapping[str, object]
    ) -> list[dict[str, object]]:
        """Returns the chosen violations, or the ledger's own rows.

        Args:
            statement: The SQL.
            parameters: The parameters.

        Returns:
            The rows.
        """
        for cue, rows in self.violations.items():
            if cue in statement:
                self.statements.append(statement)
                self.parameters.append(parameters)
                return [dict(row) for row in rows]
        return super().query(statement, parameters)


class Scripted:
    """A writer that returns a fixed reply and keeps the prompts.

    Attributes:
        name: The writer's name.
        text: The reply it always gives.
        prompts: The prompts it received.
    """

    def __init__(self, text: str) -> None:
        """Creates the writer.

        Args:
            text: The reply it always gives.
        """
        self.name = "scripted"
        self.text = text
        self.prompts: list[str] = []

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Records the prompt and returns the reply.

        Args:
            prompt: The prompt.
            schema: The schema, ignored.

        Returns:
            The fixed reply.
        """
        del schema  # The reply is fixed.
        self.prompts.append(prompt)
        return self.text


def reply(figures: Sequence[values.Figure]) -> str:
    """Writes figures as the JSON a model would reply with.

    Args:
        figures: The figures.

    Returns:
        The JSON text.
    """
    return json.dumps(
        {
            "figures": [
                {
                    "label": figure.label,
                    "text": figure.text,
                    "page": figure.page,
                    "heading": figure.heading,
                    "unit": figure.unit,
                }
                for figure in figures
            ]
        }
    )
