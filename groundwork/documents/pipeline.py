# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The pipeline: one statement document, from pages to ledger.

The pipeline tells the chapter's whole story for one document. The
locator finds the statement pages, the extractor reads the printed
figures, the normalizer turns them into facts, the checks prove each
fact, and the ledger appends them. Facts that pass are loaded as
validated; facts that fail are appended with status "review" and
their reasons, so they are held, never loaded as good.

When an XBRL source is given, the entity's filed facts are fetched
and the checks compare each value with the filing's (V7). When the
pack's checks.sql assertions are given, they run last, against the
facts the ledger now holds, and any fact an assertion's rows name is
loaded again as "review" with the assertion's message as its reason.

A document is read once per extractor: a document digest and
extractor name recorded as "loaded" make run a no-op, so retried
notifications and nightly reconciles cost nothing. The document is
recorded as "loading" before its facts and "loaded" after, and the
facts for the pair are replaced as a unit, so a crash in between is
repaired by the next run without duplicating any fact. A document
with no statement pages is recorded "unlocated", and one whose pages
give no facts "empty"; both count as read, and the ledger's gaps
query lists them so they are never mistaken for complete.

Example:
    >>> Result().skipped
    False
"""

import dataclasses
from collections.abc import Callable, Mapping, Sequence

from groundwork.core import seams
from groundwork.core import values
from groundwork.documents import assertions
from groundwork.documents import checks
from groundwork.documents import ledger
from groundwork.documents import locator
from groundwork.documents import normalizer

# Pylint reads the Extractor seam's stub body and wrongly infers that
# extract returns nothing.
# pylint: disable=assignment-from-no-return


@dataclasses.dataclass(frozen=True, slots=True)
class Result:
    """What one pipeline run did with a document.

    Attributes:
        loaded: The facts loaded as validated.
        held: The facts held for review.
        reasons: Why each held fact is held.
        skipped: True when the document was already read by this
            extractor, so nothing was done.
        status: How the read ended: "loaded"; "unlocated" when no
            statement pages were found; "empty" when pages were found
            but gave no facts; "skipped" when it was already read.
    """

    loaded: tuple[values.Fact, ...] = ()
    held: tuple[values.Fact, ...] = ()
    reasons: Mapping[values.Fact, tuple[str, ...]] = dataclasses.field(
        default_factory=dict
    )
    skipped: bool = False
    status: str = "loaded"


@dataclasses.dataclass(frozen=True)
class Pipeline:
    """Turns statement documents into checked ledger facts.

    Attributes:
        locator: Finds the statement pages.
        extractor: Reads the printed figures.
        normalizer: Converts figures to facts.
        checks: Proves each fact.
        ledger: Appends facts and records each document read.
        schema: The pack's extraction schema.
        xbrl: Gives an entity's XBRL facts, for V7, such as an XBRL
            source's facts method; None when no XBRL source is
            configured.
        audit: Runs the pack's checks.sql against the loaded facts;
            None to skip it.
    """

    locator: locator.Locator
    extractor: seams.Extractor
    normalizer: normalizer.Normalizer
    checks: checks.Checks
    ledger: ledger.Ledger
    schema: Mapping[str, object]
    xbrl: Callable[[str], Sequence[values.Fact]] | None = None
    audit: assertions.Assertions | None = None

    def run(
        self,
        document: values.Document,
        texts: Sequence[str],
        entity: str,
        basis: str,
        currency: str,
    ) -> Result:
        """Reads one document into the ledger, once per extractor.

        Side effects: fetches the entity's XBRL facts when a source
        is given; replaces the document's facts in ledger.facts, and
        again with the marked facts held when a checks.sql assertion
        fails; and appends "loading" then "loaded" or "empty" rows to
        ledger.documents. A document with no located pages gets only
        an "unlocated" row.

        Args:
            document: The source document.
            texts: The text layer of each page, in page order.
            entity: The reporting entity's identifier.
            basis: "standalone" or "consolidated".
            currency: The ISO currency code of the statement.

        Returns:
            The facts loaded and held, or a skipped result when the
            document was already read by this extractor.

        Raises:
            groundwork.core.errors.Invalid: A figure cannot be
                normalized, a rule or checks.sql is malformed or the
                ledger rejected a row. The document is not recorded as
                loaded, so a rerun retries.
        """
        name = self.extractor.name
        if self.ledger.seen(document.digest, name):
            return Result(skipped=True, status="skipped")
        pages = self.locator.pages(texts)
        if not pages:
            self.ledger.record(document, name, pages, "unlocated")
            return Result(status="unlocated")
        figures = self.extractor.extract(document, pages, self.schema)
        facts = [
            dataclasses.replace(fact, document=document.digest)
            for fact in self.normalizer.facts(figures, entity, basis, currency)
        ]
        outcomes = self.checks.run(
            facts,
            dict(enumerate(texts, start=1)),
            self.ledger.facts(entity, basis),
            self.xbrl(entity) if self.xbrl else (),
        )
        reasons = {
            outcome.fact: outcome.reasons
            for outcome in outcomes
            if outcome.reasons
        }
        checked = [outcome.fact for outcome in outcomes]
        self.ledger.record(document, name, pages, "loading")
        self.ledger.load(document.digest, name, checked, reasons)
        checked, reasons = self.audited(document.digest, checked, reasons)
        status = "loaded" if checked else "empty"
        self.ledger.record(document, name, pages, status)
        return Result(
            loaded=tuple(fact for fact in checked if fact.status != "review"),
            held=tuple(fact for fact in checked if fact.status == "review"),
            reasons=reasons,
            status=status,
        )

    def audited(
        self,
        digest: str,
        facts: Sequence[values.Fact],
        reasons: Mapping[values.Fact, tuple[str, ...]],
    ) -> tuple[list[values.Fact], dict[values.Fact, tuple[str, ...]]]:
        """Runs checks.sql over the loaded facts and holds what fails.

        Side effects: runs the assertions through the ledger's client
        and, when any fact is marked, replaces the document's facts
        in ledger.facts with the marked ones held for review.

        Args:
            digest: The digest of the document whose facts loaded.
            facts: The facts just loaded.
            reasons: Why each held fact is held.

        Returns:
            The facts, with every marked fact set to "review", and the
            reasons of every held fact, the assertions' included.

        Raises:
            groundwork.core.errors.Invalid: checks.sql is malformed
                or the ledger rejected a row.
        """
        if self.audit is None or not facts:
            return list(facts), dict(reasons)
        marked = self.audit.check(digest, facts)
        if not marked:
            return list(facts), dict(reasons)
        held: list[values.Fact] = []
        merged: dict[values.Fact, tuple[str, ...]] = {}
        for fact in facts:
            found = (*reasons.get(fact, ()), *marked.get(fact, ()))
            kept = (
                dataclasses.replace(fact, status="review")
                if fact in marked
                else fact
            )
            held.append(kept)
            if found:
                merged[kept] = found
        self.ledger.load(digest, self.extractor.name, held, merged)
        return held, merged
