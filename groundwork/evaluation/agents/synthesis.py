# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Synthesis: dual gold from two independent solvers that agree.

A family whose oracle is "dual" draws on a real dataset, where no
truth is known by construction. A synthesizer reads the surveyed
schema, only tables and columns and never a value, and drafts natural
questions. Two solvers, each on a different model, write SQL for
each question from the same schema without seeing each other's.

Code decides what becomes gold. Both statements run read-only through
the source, with the running identity's credentials and the server's
limits, so a statement that would write is refused by the source as
a breach. The gold is the result rows only when both results are
equal as sets of rows; otherwise the question is dropped and the
dispute recorded. A result that reaches the row cap may be cut
short, so it is disputed too.

A drafted question may name its total: the same measure asked
without the breakdown. Both solvers answer it as well, and when they
agree, the total and each row's one number become the gold's terms,
which the family's "parts" relation checks. Agreement alone never
gates: dual gold counts only when those relations hold and a
person's audit passed.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.agents import synthesis
    >>> synthesis.same(((1, "a"),), (("a", 1.0),))
    True
    >>> asset = values.Asset(
    ...     source="shop", name="p.retail.orders", kind="table",
    ...     columns=(values.Column("status", "STRING"),))
    >>> print(synthesis.schema([asset]))
    Table p.retail.orders
      status STRING
"""

import dataclasses
import datetime
import decimal
import json
from collections.abc import Mapping, Sequence

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation.agents import reply

Row = tuple[object, ...]
PLACES = 6
DRAFTS = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "total": {"type": "string"},
                },
                "required": ["text"],
            },
        },
    },
    "required": ["questions"],
}
STATEMENT = {
    "type": "object",
    "properties": {"sql": {"type": "string"}},
    "required": ["sql"],
}
COMPOSE = """\
These are the tables of a dataset: names, columns and types only.

{schema}

Write {count} questions a business analyst would ask that one SQL
query over these tables answers. Prefer a breakdown of one measure by
one category, such as order counts by status. For a breakdown, also
write "total": the same measure asked overall, without the breakdown,
so the parts can be checked against it; leave it empty otherwise.
State no values you have not been shown.

Answer as JSON: {{"questions": [{{"text": "...", "total": "..."}}]}}
"""
SOLVE = """\
These are the tables of a dataset: names, columns and types only.

{schema}

Write one BigQuery Standard SQL statement that answers the question
below from these tables. It must begin with SELECT or WITH, name each
table fully qualified in backticks, and return only the columns the
answer needs.

Question: {question}

Answer as JSON: {{"sql": "..."}}
"""


@dataclasses.dataclass(frozen=True, slots=True)
class Sketch:
    """A question the synthesizer drafted, not yet solved.

    Attributes:
        text: The question.
        total: The same measure asked overall, or "" when none.
    """

    text: str
    total: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class Solved:
    """A drafted question both solvers agreed on.

    Attributes:
        text: The question.
        rows: The agreed result rows, the gold.
        terms: The total and each row's number, for the relations;
            empty when the question named no total.
        statements: Each solver's SQL, for the people who audit.
    """

    text: str
    rows: tuple[Row, ...]
    terms: Mapping[str, float] = dataclasses.field(default_factory=dict)
    statements: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Dispute:
    """A drafted question that was dropped, and why.

    Attributes:
        text: The question, or "" when the reply was malformed.
        reason: Why no gold was admitted, for people.
    """

    text: str
    reason: str


@dataclasses.dataclass(frozen=True, slots=True)
class Outcome:
    """What one synthesis admitted and what it dropped.

    Attributes:
        admitted: The questions with agreed gold.
        disputes: Every dropped question with its reason.
    """

    admitted: tuple[Solved, ...] = ()
    disputes: tuple[Dispute, ...] = ()


def schema(assets: Sequence[values.Asset]) -> str:
    """Describes tables and their columns, without a single value.

    Sensitive columns are left out, as are restricted tables, whose
    rows depend on who asks.

    Args:
        assets: The surveyed assets.

    Returns:
        One block per table: its name, then each column and type.
    """
    blocks = []
    for asset in assets:
        if asset.restricted:
            continue
        lines = [f"Table {asset.name}"]
        lines += [
            f"  {column.name} {column.kind}"
            for column in asset.columns
            if not column.sensitive
        ]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def cell(value: object) -> object:
    """Gives a result cell a form JSON and the rows judge both read.

    Args:
        value: A cell as the source returned it.

    Returns:
        The cell: flags, whole numbers, floats, text and None stay;
        a decimal becomes a float; a date or anything else, its text.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return str(value)


def shape(value: object) -> str:
    """Writes one cell the way two equal results write it.

    Args:
        value: A result cell.

    Returns:
        Numbers rounded to six places, other cells as their text.
    """
    found = cell(value)
    if isinstance(found, bool) or found is None:
        return repr(found)
    if isinstance(found, (int, float)):
        return repr(round(float(found), PLACES) + 0.0)
    return f"'{found}'"


def same(left: Sequence[Row], right: Sequence[Row]) -> bool:
    """Compares two results as sets of rows.

    Row order and column order are ignored, so two solvers that
    select the same columns in another order agree.

    Args:
        left: One result's rows.
        right: The other result's rows.

    Returns:
        True when both hold the same rows.
    """

    def rows(found: Sequence[Row]) -> frozenset[tuple[str, ...]]:
        """Reduces rows to comparable keys.

        Args:
            found: The rows.

        Returns:
            Each row's cells, written and sorted.
        """
        return frozenset(tuple(sorted(map(shape, row))) for row in found)

    return rows(left) == rows(right)


def number(row: Row) -> float | None:
    """Finds the one number a row holds.

    Args:
        row: A result row.

    Returns:
        The number, or None when the row holds none or several.
    """
    found = [
        float(value)
        for value in row
        if isinstance(value, (int, float, decimal.Decimal))
        and not isinstance(value, bool)
    ]
    return found[0] if len(found) == 1 else None


def terms(rows: Sequence[Row], total: float) -> dict[str, float]:
    """Names the quantities the "parts" relation reads.

    Args:
        rows: The agreed breakdown.
        total: The agreed overall figure.

    Returns:
        "total", and "part<n>" for each row when every row holds one
        number; only "total" otherwise.
    """
    parts = [number(row) for row in rows]
    found = {"total": total}
    if parts and all(part is not None for part in parts):
        found.update(
            {
                f"part{index}": float(part or 0.0)
                for index, part in enumerate(parts, 1)
            }
        )
    return found


class Synthesizer:
    """Drafts natural questions from a surveyed schema.

    Attributes:
        writer: The model that drafts the questions.
    """

    def __init__(self, writer: seams.Writer) -> None:
        """Chooses the writer.

        Args:
            writer: The model that drafts the questions.
        """
        self.writer = writer

    def compose(
        self, assets: Sequence[values.Asset], count: int
    ) -> tuple[Sketch, ...]:
        """Drafts questions the tables can answer.

        Args:
            assets: The surveyed assets; only their names, columns
                and types reach the writer.
            count: How many questions to draft.

        Returns:
            At most count drafted questions.

        Raises:
            groundwork.core.errors.Invalid: The reply is not a JSON
                object listing questions with text.
        """
        prompt = COMPOSE.format(schema=schema(assets), count=count)
        found = reply.read(self.writer.write(prompt, DRAFTS)).get("questions")
        if not isinstance(found, list):
            raise errors.Invalid('"questions" is not a list')
        sketches = []
        for entry in found[:count]:
            if not isinstance(entry, Mapping) or not isinstance(
                entry.get("text"), str
            ):
                raise errors.Invalid(
                    f"a drafted question is malformed: {entry}"
                )
            total = entry.get("total")
            sketches.append(
                Sketch(
                    text=str(entry["text"]).strip(),
                    total=total.strip() if isinstance(total, str) else "",
                )
            )
        return tuple(sketches)


class Solver:
    """Writes SQL for a question from a surveyed schema.

    Attributes:
        writer: The model that writes the SQL.
        name: The model's identifier.
    """

    def __init__(self, writer: seams.Writer) -> None:
        """Chooses the writer.

        Args:
            writer: The model that writes the SQL.
        """
        self.writer = writer
        self.name = writer.name

    def solve(self, question: str, assets: Sequence[values.Asset]) -> str:
        """Writes one statement that answers a question.

        Args:
            question: The question.
            assets: The surveyed assets; only their names, columns
                and types reach the writer.

        Returns:
            The SQL, unchecked: the source decides whether it runs.

        Raises:
            groundwork.core.errors.Invalid: The reply holds no SQL.
        """
        prompt = SOLVE.format(schema=schema(assets), question=question)
        found = reply.read(self.writer.write(prompt, STATEMENT)).get("sql")
        if not isinstance(found, str) or not found.strip():
            raise errors.Invalid(f"{self.name} wrote no SQL")
        return found.strip()


@dataclasses.dataclass(frozen=True)
class Dual:
    """Admits drafted questions whose two solvers' results agree.

    Attributes:
        synthesizer: Drafts the questions.
        solvers: The two solvers, on different models.
        source: Runs both statements read-only.
        dataset: The dataset the questions draw on, as
            "project.dataset"; only its assets are described.
        credentials: The running identity's read-only credentials.
        limits: The caps every statement obeys.
        universe: The universe name families draw on it by.
    """

    synthesizer: Synthesizer
    solvers: tuple[Solver, ...]
    source: seams.Source
    dataset: str
    credentials: object = None
    limits: values.Limits = values.Limits()
    universe: str = "retail"

    def __post_init__(self) -> None:
        """Refuses anything but two solvers on different models.

        Raises:
            groundwork.core.errors.Invalid: There are not exactly two
                solvers, or both use the same model.
        """
        if len(self.solvers) != 2:
            raise errors.Invalid("dual gold needs exactly two solvers")
        first, second = self.solvers
        if first.name == second.name:
            raise errors.Invalid(
                f"both solvers use {first.name}; dual gold needs two"
                " different models"
            )

    def survey(self) -> list[values.Asset]:
        """Reads the schema of the dataset's tables.

        Returns:
            The source's assets in the dataset.
        """
        prefix = f"{self.dataset}."
        return [
            asset
            for asset in self.source.survey()
            if asset.name.startswith(prefix)
        ]

    def questions(self, count: int) -> Outcome:
        """Drafts questions and admits those whose solvers agree.

        Args:
            count: How many questions to draft.

        Returns:
            The admitted questions and every dispute.
        """
        assets = self.survey()
        try:
            sketches = self.synthesizer.compose(assets, count)
        except errors.Error as error:
            return Outcome(disputes=(Dispute("", f"malformed: {error}"),))
        admitted: list[Solved] = []
        disputes: list[Dispute] = []
        for sketch in sketches:
            try:
                admitted.append(self.settle(sketch, assets))
            except errors.Error as error:
                reason = f"{type(error).__name__}: {error}"
                disputes.append(Dispute(sketch.text, reason))
        return Outcome(tuple(admitted), tuple(disputes))

    def settle(self, sketch: Sketch, assets: Sequence[values.Asset]) -> Solved:
        """Solves one drafted question twice and admits agreement.

        Args:
            sketch: The drafted question.
            assets: The surveyed assets.

        Returns:
            The question with its agreed rows and terms.

        Raises:
            groundwork.core.errors.Invalid: The solvers disagree, a
                result reaches the row cap, or the total is not one
                agreed number.
            groundwork.core.errors.Breach: The source refused a
                statement as a write or over a limit.
            groundwork.core.errors.Error: The source failed otherwise.
        """
        rows, statements = self.agree(sketch.text, assets)
        found: dict[str, float] = {}
        if sketch.total:
            whole, extra = self.agree(sketch.total, assets)
            total = number(whole[0]) if len(whole) == 1 else None
            if total is None:
                raise errors.Invalid("the total is not one number")
            found = terms(rows, total)
            statements += extra
        return Solved(
            text=sketch.text,
            rows=tuple(tuple(cell(value) for value in row) for row in rows),
            terms=found,
            statements=statements,
        )

    def run(self, statement: str) -> values.Receipt:
        """Runs one solver's statement read-only through the source.

        Args:
            statement: The SQL.

        Returns:
            The receipt, with at most limits.rows rows.

        Raises:
            groundwork.core.errors.Breach: The statement would write
                or exceed a limit.
            groundwork.core.errors.Error: The source failed otherwise.
        """
        return self.source.query(statement, self.credentials, self.limits)

    def agree(
        self, question: str, assets: Sequence[values.Asset]
    ) -> tuple[tuple[Row, ...], tuple[str, ...]]:
        """Has each solver answer a question and compares the rows.

        Args:
            question: The question.
            assets: The surveyed assets.

        Returns:
            The first solver's rows and both statements.

        Raises:
            groundwork.core.errors.Invalid: The results differ, or one
                reaches the row cap and may be cut short.
            groundwork.core.errors.Error: A solver wrote no SQL, or
                the source refused or failed a statement.
        """
        statements = tuple(
            solver.solve(question, assets) for solver in self.solvers
        )
        results = []
        for solver, statement in zip(self.solvers, statements):
            receipt = self.run(statement)
            if len(receipt.rows) >= self.limits.rows:
                raise errors.Invalid(
                    f"{solver.name}'s result reaches the {self.limits.rows}"
                    " row cap"
                )
            results.append(receipt.rows)
        if not same(results[0], results[1]):
            raise errors.Invalid(
                "the solvers disagree: "
                + json.dumps([solver.name for solver in self.solvers])
            )
        return results[0], statements
