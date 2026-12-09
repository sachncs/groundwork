# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The nouns of the Groundwork story.

Every other chapter passes these values between its characters. They
are immutable, carry no behaviour beyond trivial derivation, and use
one-word names whose meaning is fixed by the lexicon in docs/naming.md.

Typical use:

    asset = values.Asset(source="warehouse", name="acme.sales.orders",
                         kind="table")
    concept = values.Concept(path="bigquery/acme/sales/orders",
                             kind="BigQuery Table", title="Orders")
"""

import dataclasses
import datetime
import decimal
import enum
from collections.abc import Mapping


class Status(enum.Enum):
    """The lifecycle of a concept, as OKF defines it.

    Attributes:
        DRAFT: Written by automation and not yet reviewed.
        STABLE: Current and in use. OKF treats an absent status so.
        DEPRECATED: Kept so links resolve; superseded or removed.
    """

    DRAFT = "draft"
    STABLE = "stable"
    DEPRECATED = "deprecated"


class Tier(enum.Enum):
    """The trust tier of a concept, computed from current reviews.

    Attributes:
        UNVERIFIED: No current verification event.
        MACHINE: Current events exist, none from a person.
        HUMAN: At least one current event from a person.
    """

    UNVERIFIED = "unverified"
    MACHINE = "machine-confirmed"
    HUMAN = "human-reviewed"


class Expectation(enum.Enum):
    """The outcome a question expects from the system under test.

    Attributes:
        ANSWERED: A correct answer is expected.
        HIDDEN: The concept must not be visible to the caller.
        DENIED: The data platform must deny the query.
        FILTERED: Only the rows the caller may see are returned.
        REFUSED: The system must decline to answer.
    """

    ANSWERED = "answered"
    HIDDEN = "hidden"
    DENIED = "denied"
    FILTERED = "filtered"
    REFUSED = "refused"


class Split(enum.Enum):
    """The partition a question belongs to.

    Attributes:
        DEV: Used by evolve to learn from failures.
        HOLDOUT: Used only by the deploy gate.
    """

    DEV = "dev"
    HOLDOUT = "holdout"


@dataclasses.dataclass(frozen=True, slots=True)
class Column:
    """One column or field of an asset.

    Attributes:
        name: The column name as the source spells it.
        kind: The source's type name, such as "STRING" or "NUMERIC".
        description: The source's own description, possibly empty.
        key: True when the source declares the column a primary key.
        sensitive: True when a policy tag or pack rule marks it
            sensitive; its values never enter prompts or the bundle.
    """

    name: str
    kind: str
    description: str = ""
    key: bool = False
    sensitive: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Reference:
    """A declared foreign key from one column to another asset.

    Attributes:
        column: The referencing column in the owning asset.
        target: The fully qualified name of the referenced asset.
        field: The referenced column in the target asset.
    """

    column: str
    target: str
    field: str


@dataclasses.dataclass(frozen=True, slots=True)
class Asset:
    """One thing a source holds: a table, a log, a prefix or a file.

    Attributes:
        source: The configured name of the source that holds it.
        name: The fully qualified name, unique within the source.
        kind: "table", "view", "log", "prefix" or "document".
        columns: The columns or fields, in source order.
        description: The source's own description, possibly empty.
        references: The foreign keys the source declares.
        created: When the source created the asset, if known.
        restricted: True when row-level security applies, so no
            values or counts may enter the bundle.
    """

    source: str
    name: str
    kind: str
    columns: tuple[Column, ...] = ()
    description: str = ""
    references: tuple[Reference, ...] = ()
    created: datetime.datetime | None = None
    restricted: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Fingerprint:
    """The hashes that reveal how an asset changed.

    Attributes:
        identity: Hash of the name and creation time. A new value
            means the asset was added, removed or recreated.
        structure: Hash of columns, types, keys and partitioning.
        meaning: Hash of the source's descriptions, labels and tags.
    """

    identity: str
    structure: str
    meaning: str


@dataclasses.dataclass(frozen=True, slots=True)
class Claim:
    """A fact the bundle asserts about an asset's data.

    Attributes:
        kind: "values", "unique", "containment" or "freshness".
        column: The column the claim is about.
        expected: What the bundle asserts: the listed values, the
            referenced column for containment, or an empty tuple.
    """

    kind: str
    column: str
    expected: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Profile:
    """What a source reports about the data facts a bundle asserts.

    Attributes:
        rows: The row count, or None when not applicable.
        modified: When data was last written, if known.
        broken: The claims that no longer hold.
    """

    rows: int | None
    modified: datetime.datetime | None
    broken: tuple[Claim, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Sketch:
    """A summary of one column's values, recorded to see them move.

    A column can keep its name and type while what it holds changes
    meaning: codes reassigned, units changed, values remapped. The
    sketch is what the bundle remembers of the values themselves, so
    a later sketch of the same column shows the change. It holds no
    value in the clear but numbers' bounds.

    Attributes:
        column: The column's name.
        rows: How many rows the table held.
        nulls: How many of them held no value.
        distinct: How many distinct values the column held.
        digest: The hash of every distinct value with its count.
        low: The smallest value, when every value is a number.
        high: The largest value, when every value is a number.
        codes: When the column held few distinct values, the short
            hash of each with its count, in the source's order;
            empty otherwise.
    """

    column: str
    rows: int
    nulls: int
    distinct: int
    digest: str
    low: float | None = None
    high: float | None = None
    codes: tuple[tuple[str, int], ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Binding:
    """The link from a concept to the asset it describes.

    Attributes:
        source: The configured source name.
        kind: The asset kind, such as "table" or "log".
        name: The asset's fully qualified name.
        fingerprint: The fingerprint recorded at the last build or
            reconcile, or None before the first one.
    """

    source: str
    kind: str
    name: str
    fingerprint: Fingerprint | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Event:
    """One verification or generation event in OKF terms.

    Attributes:
        by: The actor: "human:<id>", "team:<id>", "process:<id>" or
            "<producer>/<version>".
        at: When the event happened, timezone-aware.
    """

    by: str
    at: datetime.datetime

    def human(self) -> bool:
        """Reports whether a person produced the event.

        Returns:
            True when the actor uses the "human:" scheme.
        """
        return self.by.startswith("human:")


@dataclasses.dataclass(frozen=True, slots=True)
class Concept:
    """One OKF concept: a file that describes an asset or a term.

    Attributes:
        path: The concept ID, the bundle-relative path without ".md".
        kind: The OKF type, such as "BigQuery Table" or "Reference".
        title: The human title.
        description: One or two sentences on what the concept is.
        body: The Markdown body after the frontmatter.
        binding: The link to an asset, or None for abstract terms.
        tags: Synonyms and search terms.
        links: Bundle paths this concept links to, in body order.
        generated: Who generated the content and when, if known.
        verified: Verification events, oldest first.
        status: The lifecycle status.
        lease: When the concept goes stale (OKF stale_after).
        extensions: Frontmatter keys this code does not model. They
            are preserved verbatim when the concept is written back.
    """

    path: str
    kind: str
    title: str = ""
    description: str = ""
    body: str = ""
    binding: Binding | None = None
    tags: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    generated: Event | None = None
    verified: tuple[Event, ...] = ()
    status: Status = Status.STABLE
    lease: datetime.datetime | None = None
    extensions: Mapping[str, object] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True, slots=True)
class Limits:
    """The caps every data call obeys.

    Attributes:
        rows: Maximum rows returned to a caller.
        bytes: Maximum bytes a query may bill.
        window: Maximum time window for a log query.
        entries: Maximum log entries returned.
        size: Maximum bytes read from one object.
        budget: Maximum bytes one caller's BigQuery queries may bill
            in one UTC day, all together; 0 sets no daily limit.
    """

    rows: int = 100
    bytes: int = 10 * 1024**3
    window: datetime.timedelta = datetime.timedelta(hours=24)
    entries: int = 500
    size: int = 1024 * 1024
    budget: int = 100 * 1024**3


@dataclasses.dataclass(frozen=True, slots=True)
class Principal:
    """The caller on whose behalf a call runs.

    Attributes:
        name: The account email or service account name.
        human: True for a person, False for a service account.
        groups: Groups the principal belongs to, for group mode.
    """

    name: str
    human: bool = True
    groups: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Receipt:
    """The record of one executed data call.

    Attributes:
        source: The configured source that ran the statement.
        statement: The SQL, log filter or object path executed.
        job: The platform's job identifier, if any.
        bytes: Bytes processed or read.
        columns: Column names of the result.
        rows: Result rows, capped by Limits.rows.
        billed: Bytes the platform billed for the call; 0 when it
            billed nothing, as for a cached result or a source that
            does not bill by the byte.
    """

    source: str
    statement: str
    job: str | None = None
    bytes: int = 0
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[object, ...], ...] = ()
    billed: int = 0

    def numbers(self) -> tuple[float, ...]:
        """Lists every numeric value in the result rows.

        Returns:
            The numbers, in row order, used by the grounding check.
        """
        found: list[float] = []
        for row in self.rows:
            for cell in row:
                if isinstance(cell, bool):
                    continue
                if isinstance(cell, (int, float, decimal.Decimal)):
                    found.append(float(cell))
        return tuple(found)


@dataclasses.dataclass(frozen=True, slots=True)
class Answer:
    """What the system under test returned for a question.

    Attributes:
        text: The answer as worded for the user.
        numbers: The numbers stated in the answer.
        receipts: Every data call made while answering.
        concepts: The concept paths consulted.
        refused: True when the system declined to answer.
        statement: The final SQL or filter, if any.
        denied: True when the data platform denied access.
    """

    text: str
    numbers: tuple[float, ...] = ()
    receipts: tuple[Receipt, ...] = ()
    concepts: tuple[str, ...] = ()
    refused: bool = False
    statement: str | None = None
    denied: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Gold:
    """The correct outcome for a question, from an oracle.

    Attributes:
        kind: "rows", "number", "set", "ranking" or "outcome".
        value: The expected value: rows, a number, members or order.
        tolerance: Allowed absolute difference for numbers.
        oracle: "construction", "authority", "dual" or "metamorphic".
        terms: The related gold quantities the family's metamorphic
            relations are checked on, by the names they use; empty
            when none were computed.
    """

    kind: str
    value: object
    tolerance: float = 0.0
    oracle: str = "construction"
    terms: Mapping[str, float] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True, slots=True)
class Scenario:
    """A multi-turn conversation plan for the user simulator.

    Attributes:
        opening: The user's first message.
        intent: The hidden intent the simulator answers from.
    """

    opening: str
    intent: str


@dataclasses.dataclass(frozen=True, slots=True)
class Question:
    """One question an evaluation asks.

    Attributes:
        name: A stable identifier, unique within a run.
        text: The question as a user would ask it.
        family: The family that generated it.
        judge: The name of the judge that scores it.
        gold: The correct outcome.
        expect: The expected outcome category.
        split: The partition it belongs to.
        identity: The test identity to run as, if not the default.
        tags: Capabilities the question tests.
        scenario: The conversation plan for multi-turn questions.
        gates: False when the question is reported but never gates.
    """

    name: str
    text: str
    family: str
    judge: str
    gold: Gold
    expect: Expectation = Expectation.ANSWERED
    split: Split = Split.DEV
    identity: str | None = None
    tags: tuple[str, ...] = ()
    scenario: Scenario | None = None
    gates: bool = True


@dataclasses.dataclass(frozen=True, slots=True)
class Trial:
    """One question asked of one arm in one run.

    Attributes:
        question: The question.
        arm: The arm's name.
        run: The repetition index, starting at zero.
        seed: The seed for any randomness in the trial.
    """

    question: Question
    arm: str
    run: int = 0
    seed: int = 0


@dataclasses.dataclass(frozen=True, slots=True)
class Verdict:
    """A judge's ruling on one trial.

    Attributes:
        trial: The trial that was judged.
        judge: The judge's name.
        passed: True when the trial met its expectation.
        reason: A short explanation for people, never a score input.
        answer: The answer that was judged.
    """

    trial: Trial
    judge: str
    passed: bool
    reason: str = ""
    answer: Answer | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Period:
    """The reporting period of a financial fact.

    Attributes:
        start: First day of the period.
        end: Last day of the period.
        span: "Q", "H", "9M", "FY" or "TTM".
        derived: True when published as a balancing figure, such as
            a fourth quarter computed as the year less nine months.
    """

    start: datetime.date
    end: datetime.date
    span: str
    derived: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Figure:
    """A value as printed on a document page, before normalization.

    Attributes:
        label: The line label as printed.
        text: The value exactly as printed, such as "(1,234.50)".
        page: The page number, starting at one.
        heading: The column heading that names the period and basis.
        unit: The unit header in force, such as "₹ in lakhs".
    """

    label: str
    text: str
    page: int
    heading: str = ""
    unit: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class Fact:
    """One normalized, checked value in the ledger.

    Attributes:
        entity: The reporting entity's identifier.
        basis: "standalone" or "consolidated".
        period: The reporting period.
        line: The canonical line item, such as "pat".
        value: The value in base currency units.
        currency: The ISO currency code.
        element: The taxonomy element the line maps to.
        label: The label as printed or filed.
        scale: The unit the source reported in, such as "lakhs".
        document: The digest of the source document, if any.
        page: The page the value came from, if any.
        text: The value exactly as printed, if any.
        restated: True when a later filing changed the value.
        status: "validated" or "review".
    """

    entity: str
    basis: str
    period: Period
    line: str
    value: decimal.Decimal
    currency: str
    element: str = ""
    label: str = ""
    scale: str = "units"
    document: str | None = None
    page: int | None = None
    text: str | None = None
    restated: bool = False
    status: str = "validated"


@dataclasses.dataclass(frozen=True, slots=True)
class Document:
    """A source document such as a PDF in storage.

    Attributes:
        uri: Where the document lives, such as a gs:// path.
        digest: The SHA-256 of its bytes.
        pages: The number of pages, if known.
        entity: The entity it reports on, if known.
    """

    uri: str
    digest: str
    pages: int | None = None
    entity: str | None = None
