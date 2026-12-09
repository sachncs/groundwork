# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tools: what the server answers, for one caller at a time.

Each tool runs as its caller. Search, concept and related show only
the concepts the caller may see; a hidden concept is reported exactly
as a missing one, so its existence never leaks. Within what the
caller sees, trust orders and labels concepts but never drops them.

Data comes only from the caller's own credentials. query hands a
statement to the named source; metric runs an Attested Computation's
SQL and then its attester, both with bound parameters, and reports
whether the attestation passed. Before query or check reads SQL, the
tables it names are held to what the caller sees (see guard): a
hidden table reads as missing, and on a SQLite source, which has no
credentials of its own behind the server, so does any table the
bundle does not bind.

Every BigQuery statement, a query or a metric's computation or
attester, is also held to the caller's daily byte budget (see
budget): it runs with the byte cap narrowed to what is left of the
caller's UTC day, is refused before it runs when nothing is left,
and once it has run, the bytes it billed are charged to that day. A
statement that fails is charged nothing, and no other source is
charged at all.

When a data call finds that a source no longer holds what the bundle
describes, the source raises errors.Drift. The tools raise it again
with a hint that the concept may be stale, naming the source, the
asset and the concept they can tell it was about, so the server can
log the signal the watch job reconciles from.

Retrieval's steps are tools too, so an outside agent can drive
retrieval itself (see retrieval.steps): expand follows a concept's
links, values finds the columns that hold a value a text names,
joins finds the path that connects some tables, and check compiles a
candidate query without reading a row. context runs retrieval's
whole harness for a question in one call: the notes it gathers and
the schema of the tables they reach, fitted into one budget the
caller picks within LEAST to MOST tokens; a concept or table the
caller may not see is left out, with no word that anything was.
Each answers with an excerpt, compact text of bounded size that
states the tokens it takes. The steps read the bundle, never a
source, and show only what the caller may see, so a hidden concept
reads as a missing one here too; the values they know are those the
data dictionary lists and those the build sampled into each table's
concept. check alone reaches a source: it asks a SQLite source to
EXPLAIN the query, as the caller, with the caller's credentials.

This module knows nothing of MCP; server.py adapts it to a transport.

Typical use:

    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.bundle import bundle
    >>> from groundwork.core import values
    >>> from groundwork.retrieval import search
    >>> from groundwork.server import access
    >>> from groundwork.server import budget
    >>> from groundwork.server import tools
    >>> pat = values.Concept(path="glossary/pat", kind="Reference",
    ...                      title="Profit after tax")
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     shelf = bundle.Bundle(pathlib.Path(folder))
    ...     shelf.publish([pat])
    ...     kit = tools.Tools(search.Search(shelf.load()), shelf, {}, None,
    ...                       budget.Budget(values.Limits()),
    ...                       access.Access({}, None))
    ...     ada = values.Principal(name="ada@example.com")
    ...     [hit.path for hit in kit.search(ada, "profit")]
    ['glossary/pat']
"""

import dataclasses
import functools
import hashlib
import pathlib
import re
from collections.abc import Callable, Collection, Mapping, Sequence

from sqlglot import exp

from groundwork.bundle import bundle
from groundwork.bundle import frontmatter
from groundwork.bundle import links
from groundwork.bundle import okf
from groundwork.bundle import trust
from groundwork.core import errors
from groundwork.core import lineage
from groundwork.core import seams
from groundwork.core import values
from groundwork.retrieval import checker
from groundwork.retrieval import harness
from groundwork.retrieval import lookup as lookups
from groundwork.retrieval import search
from groundwork.retrieval import steps as stepping
from groundwork.server import access
from groundwork.server import budget as budgets
from groundwork.server import parameters
from groundwork.sources import bigquery
from groundwork.sources import sqlite

KIND = "Attested Computation"
RUNTIME = "bigquery"
LIMIT = 50
LEAST = 500
MOST = 8000
BUDGET = stepping.BUDGET
SCRIPT = ".sql"
COLON = re.compile(r":(?!//)")

# Inside Tools the name search is a method, so annotations there name
# the retrieval types through these aliases.
Hits = list[search.Hit]
Relations = list[search.Relation]
Excerpt = stepping.Excerpt


@dataclasses.dataclass(frozen=True, slots=True)
class Page:
    """One concept as the concept tool returns it.

    Attributes:
        path: The concept ID.
        frontmatter: The file's frontmatter, key by key.
        body: The Markdown body.
        binding: The link to an asset, or None for abstract terms.
        tier: The trust tier.
        status: The lifecycle status.
        stale: True when the concept's lease has run out.
        conflicts: Other visible concepts that describe the same
            asset or term, in OKF's conflict order.
    """

    path: str
    frontmatter: Mapping[str, object]
    body: str
    binding: values.Binding | None
    tier: values.Tier
    status: values.Status
    stale: bool
    conflicts: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Outcome:
    """The result of running a metric.

    Attributes:
        path: The metric's concept ID.
        columns: The computation's column names.
        rows: The computation's rows.
        receipts: The computation's receipt, then the attester's.
        attested: True only when the metric declares a runtime and an
            attester, and the attester passed for this execution.
        tier: The metric's trust tier.
        parameters: The values bound, by name.
    """

    path: str
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    receipts: tuple[values.Receipt, ...]
    attested: bool
    tier: values.Tier
    parameters: Mapping[str, object]


@dataclasses.dataclass(frozen=True, slots=True)
class Summary:
    """What the about tool reports.

    Attributes:
        sha: The SHA-256 of the bundle's files.
        okf: The OKF version the root index declares.
        counts: How many visible concepts there are, in total, as
            metrics, by tier, by status and stale.
    """

    sha: str
    okf: str
    counts: Mapping[str, int]


def digest(root: pathlib.Path) -> str:
    """Hashes every file of a bundle, by path and content.

    Args:
        root: The bundle folder.

    Returns:
        The hex SHA-256 over each file's relative path and bytes, in
        path order, skipping paths hidden by a dot.
    """
    hasher = hashlib.sha256()
    files = sorted(
        file
        for file in root.rglob("*")
        if file.is_file() and not bundle.ignored(file.relative_to(root))
    )
    for file in files:
        hasher.update(file.relative_to(root).as_posix().encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(file.read_bytes())
        hasher.update(b"\0")
    return hasher.hexdigest()


def passes(receipt: values.Receipt) -> bool:
    """Rules whether an attester's result vouches for a metric.

    Args:
        receipt: The attester's receipt.

    Returns:
        True when it returned rows and every value is TRUE; a FALSE,
        a NULL, any other value or no rows at all fails.
    """
    return bool(receipt.rows) and all(
        cell is True for row in receipt.rows for cell in row
    )


def mentions(asset: str, text: str) -> int:
    """Scores how plainly a text names an asset.

    BigQuery writes a table as project:dataset.table in its errors,
    so a colon not followed by "//" reads as a dot, and backticks are
    ignored.

    Args:
        asset: The asset's fully qualified name.
        text: A platform message, statement or SQL file.

    Returns:
        2 when the full name stands in the text, 1 when only a
        BigQuery table's dataset.table does, else 0.
    """
    plain = COLON.sub(".", text).replace("`", "")
    tail = "" if asset.endswith("/") else r"(?![\w])"
    if re.search(rf"(?<![\w.]){re.escape(asset)}{tail}", plain):
        return 2
    parts = asset.split(".")
    if len(parts) == 3 and all(parts):
        short = re.escape(".".join(parts[1:]))
        if re.search(rf"(?<![\w.]){short}(?![\w])", plain):
            return 1
    return 0


def reference(value: object) -> str | None:
    """Reads a metric's computation or attester reference.

    Args:
        value: Either a path or a mapping with a resource key.

    Returns:
        The referenced path, or None when there is none.
    """
    if isinstance(value, dict):
        value = value.get("resource")
    text = okf.plain(value)
    return text or None


class Tools:
    """The server's tools, independent of any transport.

    Attributes:
        engine: Finds concepts.
        shelf: The bundle the concepts were loaded from.
        sources: Each configured source, by name.
        credentials: Issues a caller's Google credentials.
        budget: The caps every data call obeys, and the meter that
            holds each caller's BigQuery bytes to a daily budget.
        visibility: Decides which concepts exist for a caller.
        steps: Retrieval's steps over the engine's concepts, for an
            agent to drive: each table's columns read back from its
            concept, and the values the dictionary lists or the build
            sampled into it.
        sha: The SHA-256 of the bundle's files at startup.
    """

    def __init__(
        self,
        engine: search.Search,
        shelf: bundle.Bundle,
        sources: Mapping[str, seams.Source],
        credentials: seams.Credentials | None,
        budget: budgets.Budget,
        visibility: access.Access,
    ) -> None:
        """Creates the tools and hashes the bundle.

        Args:
            engine: Finds concepts; built from the bundle's concepts.
            shelf: The bundle.
            sources: Each configured source, by name.
            credentials: Issues a caller's Google credentials; None
                refuses every data call.
            budget: The caps every data call obeys, with the meter
                of each caller's daily BigQuery bytes.
            visibility: Decides which concepts exist for a caller.
        """
        self.engine = engine
        self.shelf = shelf
        self.sources = dict(sources)
        self.credentials = credentials
        self.budget = budget
        self.visibility = visibility
        concepts = list(engine.concepts.values())
        tables = stepping.tables(concepts)
        lookup = lookups.Lookup.recorded(concepts, tables)
        self.steps = stepping.Steps(
            harness.Harness(concepts, tables, lookup, engine)
        )
        self.sha = digest(shelf.root)

    def find(self, principal: values.Principal, path: str) -> values.Concept:
        """Looks up a concept the caller may see.

        Args:
            principal: The caller.
            path: The concept ID, optionally with a leading "/" or a
                trailing ".md".

        Returns:
            The concept.

        Raises:
            groundwork.core.errors.Denial: The concept is missing or
                hidden; the two are worded alike.
        """
        clean = path.strip().lstrip("/").removesuffix(".md")
        concept = self.engine.concepts.get(clean)
        if concept is None or not self.visibility.visible(principal, concept):
            raise errors.Denial(f"concept {clean!r} not found")
        return concept

    def issue(self, principal: values.Principal) -> object:
        """Issues the caller's credentials for a data call.

        Args:
            principal: The caller.

        Returns:
            The caller's Google credentials.

        Raises:
            groundwork.core.errors.Denial: No credentials can be
                issued for the caller.
        """
        if self.credentials is None:
            raise errors.Denial("no credentials are configured")
        return self.credentials.issue(principal)

    def search(
        self,
        principal: values.Principal,
        query: str,
        kinds: Collection[str] | None = None,
        source: str | None = None,
        limit: int = 10,
    ) -> Hits:
        """Finds the visible concepts that best answer a query.

        Args:
            principal: The caller.
            query: Free text, a concept ID or an asset name.
            kinds: The OKF types to keep, or None for all.
            source: The source a bound concept must come from.
            limit: The most hits to return, from 1 to 50.

        Returns:
            The hits, each with its tier, status and staleness.
        """
        return self.engine.find(
            query,
            kinds=kinds or None,
            source=source or None,
            limit=min(max(limit, 1), LIMIT),
            visible=self.visibility.view(principal),
        )

    def concept(self, principal: values.Principal, path: str) -> Page:
        """Reads one visible concept in full.

        Args:
            principal: The caller.
            path: The concept ID.

        Returns:
            Its frontmatter, body, binding, tier, status, freshness
            and conflicts.

        Raises:
            groundwork.core.errors.Denial: The concept is missing or
                hidden.
        """
        concept = self.find(principal, path)
        return Page(
            path=concept.path,
            frontmatter=self.header(concept.path),
            body=concept.body,
            binding=concept.binding,
            tier=trust.tier(concept),
            status=concept.status,
            stale=trust.stale(concept, self.engine.clock()),
            conflicts=self.conflicts(principal, concept),
        )

    def header(self, path: str) -> dict[str, object]:
        """Reads a concept file's frontmatter as written.

        Args:
            path: The concept ID.

        Returns:
            The frontmatter fields, or an empty mapping when the file
            cannot be read.
        """
        try:
            text = self.shelf.file(path).read_text(encoding="utf-8")
            inner, _ = frontmatter.split(text)
            return dict(frontmatter.parse(inner or "").fields)
        except (OSError, errors.Invalid):
            return {}

    def conflicts(
        self, principal: values.Principal, concept: values.Concept
    ) -> tuple[str, ...]:
        """Lists the visible concepts that compete with a concept.

        Two concepts compete when they bind the same asset, or when
        neither is bound and they share a title.

        Args:
            principal: The caller.
            concept: The concept.

        Returns:
            The competing concept IDs, in OKF's conflict order.
        """

        def key(other: values.Concept) -> tuple[str, ...]:
            """Names what a concept describes.

            Args:
                other: A concept.

            Returns:
                The bound source and asset, or the folded title.
            """
            if other.binding is not None:
                return ("asset", other.binding.source, other.binding.name)
            return ("term", other.title.casefold()) if other.title else ()

        mine = key(concept)
        if not mine:
            return ()
        view = self.visibility.view(principal)
        now = self.engine.clock()
        rivals = [
            self.engine.hit(other.path, 0.0, now)
            for other in self.engine.concepts.values()
            if other.path != concept.path
            and key(other) == mine
            and view(other)
        ]
        return tuple(hit.path for hit in sorted(rivals, key=search.rank))

    def related(
        self, principal: values.Principal, path: str, depth: int = 2
    ) -> Relations:
        """Lists the visible concepts a visible concept links to.

        Args:
            principal: The caller.
            path: The concept ID to start from.
            depth: How many links to follow: 1 or 2.

        Returns:
            The concepts reached, nearest first, with link text.

        Raises:
            groundwork.core.errors.Denial: The start is missing or
                hidden.
            groundwork.core.errors.Invalid: The depth is not 1 or 2.
        """
        concept = self.find(principal, path)
        return self.engine.related(
            concept.path, depth, visible=self.visibility.view(principal)
        )

    def metric(
        self,
        principal: values.Principal,
        path: str,
        given: Mapping[str, object],
    ) -> Outcome:
        """Runs an Attested Computation and its attester as the caller.

        Both statements run with bound parameters; no value is ever
        written into SQL text.

        Args:
            principal: The caller.
            path: The metric's concept ID.
            given: The parameter values, by name.

        Returns:
            The rows, both receipts, and whether the attester passed.

        Raises:
            groundwork.core.errors.Denial: The metric is missing or
                hidden, or the platform denied the caller.
            groundwork.core.errors.Invalid: The concept is not an
                Attested Computation, a parameter is missing or
                malformed, or its SQL or source cannot be found.
            groundwork.core.errors.Breach: A statement would write or
                exceed a limit, or the caller's daily byte budget.
            groundwork.core.errors.Drift: A table the SQL reads is
                gone; the message says the metric may be stale.
        """
        concept = self.find(principal, path)
        if concept.kind != KIND:
            raise errors.Invalid(f"{concept.path!r} is not a metric")
        fields = concept.extensions
        runtime = okf.plain(fields.get("runtime"))
        if runtime not in ("", RUNTIME):
            raise errors.Invalid(f"runtime {runtime!r} is not supported")
        bound = parameters.bind(
            parameters.declare(fields.get("parameters")), given
        )
        computation = self.script(concept, fields.get("computation"))
        if computation is None:
            raise errors.Invalid(f"{concept.path!r} has no computation")
        attester = self.script(concept, fields.get("attester"))
        executor = self.executor(concept)
        credentials = self.issue(principal)
        try:
            receipts = [
                self.charge(
                    principal,
                    functools.partial(
                        executor.run,
                        script,
                        parameters.used(bound, script),
                        credentials,
                    ),
                )
                for script in (computation, attester)
                if script is not None
            ]
        except errors.Drift as error:
            texts = (str(error), computation, attester or "")
            raise self.drift(
                principal, error, executor.name, texts, concept
            ) from error
        receipt = receipts[0]
        attested = bool(runtime) and len(receipts) > 1
        attested = attested and passes(receipts[-1])
        return Outcome(
            path=concept.path,
            columns=receipt.columns,
            rows=receipt.rows,
            receipts=tuple(receipts),
            attested=attested,
            tier=trust.tier(concept),
            parameters={found.name: found.value for found in bound},
        )

    def script(self, concept: values.Concept, value: object) -> str | None:
        """Reads the SQL file a metric refers to.

        Args:
            concept: The metric.
            value: The computation or attester reference.

        Returns:
            The SQL, or None when there is no reference.

        Raises:
            groundwork.core.errors.Invalid: The reference leaves the
                bundle, is hidden, is not a .sql file, or cannot be
                read.
        """
        target = reference(value)
        if target is None:
            return None
        resolved = links.resolve(concept.path, target)
        if (
            resolved is None
            or not resolved.endswith(SCRIPT)
            or resolved.startswith("..")
            or bundle.ignored(pathlib.PurePosixPath(resolved))
        ):
            raise errors.Invalid(f"{target!r} is not SQL in the bundle")
        root = self.shelf.root.resolve()
        file = root.joinpath(*resolved.split("/")).resolve()
        if not file.is_relative_to(root):
            raise errors.Invalid(f"{target!r} is not SQL in the bundle")
        try:
            return file.read_text(encoding="utf-8")
        except OSError as error:
            raise errors.Invalid(f"cannot read {target!r}") from error

    def executor(self, concept: values.Concept) -> parameters.Executor:
        """Finds the BigQuery source that runs a metric.

        Args:
            concept: The metric.

        Returns:
            The source named by the metric's binding or its source
            key, or else the only source that runs parameters.

        Raises:
            groundwork.core.errors.Invalid: No such source exists, or
                it cannot run parameterized statements.
        """
        if concept.binding is not None:
            name = concept.binding.source
        else:
            name = okf.plain(concept.extensions.get("source"))
        if not name:
            able = [
                key
                for key, source in self.sources.items()
                if isinstance(source, parameters.Executor)
            ]
            name = able[0] if len(able) == 1 else ""
        source = self.sources.get(name)
        if not isinstance(source, parameters.Executor):
            raise errors.Invalid(f"no source runs {concept.path!r}")
        return source

    def query(
        self, principal: values.Principal, source: str, statement: str
    ) -> values.Receipt:
        """Runs a read-only statement on a named source as the caller.

        One tool serves every source: BigQuery takes SQL, logs take a
        filter with a window, and storage takes an object path.

        Args:
            principal: The caller.
            source: The configured source name.
            statement: The SQL, log filter or object path.

        Returns:
            The source's receipt, capped by the limits.

        Raises:
            groundwork.core.errors.Invalid: No source has that name.
            groundwork.core.errors.Denial: The platform denied the
                caller.
            groundwork.core.errors.Breach: The statement would write
                or exceed a limit, or on BigQuery the caller's daily
                byte budget.
            groundwork.core.errors.Drift: What the statement names is
                gone; the message says which concept may be stale.
        """
        target = self.sources.get(source)
        if target is None:
            raise errors.Invalid(f"no source named {source!r}")
        self.guard(principal, source, target, statement)
        credentials = self.issue(principal)
        try:
            if isinstance(target, (bigquery.Bigquery, parameters.Executor)):
                return self.charge(
                    principal,
                    functools.partial(target.query, statement, credentials),
                )
            return target.query(statement, credentials, self.budget.limits)
        except errors.Drift as error:
            texts = (str(error), statement)
            raise self.drift(principal, error, source, texts) from error

    def charge(
        self,
        principal: values.Principal,
        run: Callable[[values.Limits], values.Receipt],
    ) -> values.Receipt:
        """Runs one BigQuery statement within the caller's daily budget.

        Bytes are held for the statement from the caller's UTC day, as
        the tools' clock reads it, before it runs; it runs with the
        byte cap narrowed to what it holds; the hold is then settled
        with the bytes it billed. A statement that fails is charged
        nothing and its hold is given back.

        Args:
            principal: The caller.
            run: Runs the statement under the caps it is given.

        Returns:
            The statement's receipt.

        Raises:
            groundwork.core.errors.Breach: The caller's budget for the
                day is spent or held, or the statement would bill more
                than is left of it or the cap, or would write.
        """
        hold = self.budget.allow(principal, self.engine.clock())
        limits = hold.limits
        billed = 0
        try:
            receipt = run(limits)
            billed = receipt.billed
        except errors.Breach as error:
            if limits.bytes < self.budget.limits.bytes:
                raise errors.Breach(
                    f"{error}; the daily byte budget leaves {limits.bytes}"
                    " bytes today (UTC)"
                ) from error
            raise
        finally:
            self.budget.charge(principal, hold, billed)
        return receipt

    def guard(
        self,
        principal: values.Principal,
        source: str,
        target: object,
        statement: str,
    ) -> None:
        """Refuses SQL that reads a table the caller may not see.

        A table bound to a concept the caller may not see reads as
        missing, in the words a missing table gets. A SQLite source
        has no credentials of its own behind the server, so on one
        every table read must be bound to concepts the caller sees.
        A BigQuery source, bare or wrapped to run parameterized
        statements, runs as the caller, so a table no concept binds is
        left to the platform's access control. SQL that
        does not parse as one query is refused on both; a statement
        for any other source is not SQL and is not read here.

        Args:
            principal: The caller.
            source: The configured name of the source.
            target: The source the statement is for.
            statement: The statement.

        Raises:
            groundwork.core.errors.Breach: The statement is not one
                query that parses.
            groundwork.core.errors.Denial: The statement reads a
                table the caller may not see.
        """
        if isinstance(target, parameters.Executor):
            target = target.source
        if isinstance(target, sqlite.Sqlite):
            dialect, closed = target.dialect, True
        elif isinstance(target, bigquery.Bigquery):
            dialect, closed = "bigquery", False
        else:
            return
        try:
            tree = lineage.parse(statement, dialect)
        except errors.Invalid as error:
            raise errors.Breach(
                f"only one read-only query may run: {error}"
            ) from error
        catalog = lineage.Catalog(
            {
                name: ()
                for name, bound in self.steps.binders.items()
                if any(
                    concept.binding is not None
                    and concept.binding.source == source
                    for concept in bound
                )
            }
        )
        named = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
        view = self.visibility.view(principal)
        for table in tree.find_all(exp.Table):
            shown = table.sql(dialect=dialect)
            if not table.args.get("db") and table.name.lower() in named:
                continue
            try:
                name = catalog.name(table)
            except errors.Invalid:
                if closed:
                    raise errors.Denial(f"table {shown} not found") from None
                continue
            if not self.steps.shown(name, view):
                raise errors.Denial(f"table {shown} not found")

    def locate(
        self, source: str, texts: Sequence[str]
    ) -> values.Concept | None:
        """Finds the concept bound to the asset a drift is about.

        The texts are read in order, most precise first; the first
        that plainly names exactly one asset of the source decides.

        Args:
            source: The source the drift was seen on.
            texts: The platform's message, then the statement or SQL.

        Returns:
            The first concept, in OKF's conflict order, bound to that
            asset, or None when no text names exactly one asset.
        """
        bound = [
            concept
            for concept in self.engine.concepts.values()
            if concept.binding is not None and concept.binding.source == source
        ]
        now = self.engine.clock()
        for text in texts:
            scores = {
                concept.path: mentions(concept.binding.name, text)
                for concept in bound
                if concept.binding is not None
            }
            best = max(scores.values(), default=0)
            chosen = [
                concept for concept in bound if scores[concept.path] == best
            ]
            names = {
                concept.binding.name
                for concept in chosen
                if concept.binding is not None
            }
            if best and len(names) == 1:
                hits = [
                    self.engine.hit(each.path, 0.0, now) for each in chosen
                ]
                first = min(hits, key=search.rank)
                return self.engine.concepts[first.path]
        return None

    def drift(
        self,
        principal: values.Principal,
        error: errors.Drift,
        source: str,
        texts: Sequence[str],
        subject: values.Concept | None = None,
    ) -> errors.Drift:
        """Words a drift as a stale hint and names where it was seen.

        A metric's drift is about the metric itself, which the caller
        has already found. A query's is about the concept bound to
        the asset the platform's message or the statement names. It
        is named to the caller only when they may see it; as its
        asset is gone, that holds while their last grant on it is
        remembered. Otherwise the hint names no concept, exactly as
        for a concept that does not exist.

        Args:
            principal: The caller.
            error: The source's drift.
            source: The source it was seen on.
            texts: The platform's message, then the statement or SQL,
                read only to find the asset; never kept.
            subject: The metric the call ran, if any.

        Returns:
            A drift whose message says the concept may be stale, and
            which carries the source, asset and concept path.
        """
        found = self.locate(source, texts)
        concept = subject or found
        asset = None
        for holder in (found, subject):
            if asset is None and holder and holder.binding is not None:
                asset = holder.binding.name
        path = concept.path if concept is not None else None
        named = subject is not None or (
            found is not None and self.visibility.visible(principal, found)
        )
        stale = f"concept {path!r}" if named else "a concept"
        return errors.Drift(
            f"source {source!r} no longer matches the bundle, so"
            f" {stale} may be stale until the watcher reconciles it:"
            f" {error}",
            source=source,
            asset=asset,
            concept=path,
        )

    def about(self, principal: values.Principal) -> Summary:
        """Describes the bundle as the caller sees it.

        Args:
            principal: The caller; only concepts they may see count.

        Returns:
            The bundle's SHA, its OKF version and the counts.
        """
        view = self.visibility.view(principal)
        now = self.engine.clock()
        counts = dict.fromkeys(
            ("concepts", "metrics", "human", "machine", "unverified"), 0
        )
        counts.update(dict.fromkeys(("draft", "deprecated", "stale"), 0))
        tiers = {
            values.Tier.HUMAN: "human",
            values.Tier.MACHINE: "machine",
            values.Tier.UNVERIFIED: "unverified",
        }
        for concept in self.engine.concepts.values():
            if not view(concept):
                continue
            counts["concepts"] += 1
            counts["metrics"] += concept.kind == KIND
            counts[tiers[trust.tier(concept)]] += 1
            counts["draft"] += concept.status is values.Status.DRAFT
            counts["deprecated"] += concept.status is values.Status.DEPRECATED
            counts["stale"] += trust.stale(concept, now)
        return Summary(sha=self.sha, okf=self.version(), counts=counts)

    def version(self) -> str:
        """Reads the OKF version the root index declares.

        Returns:
            The okf_version value, or "" when there is none.
        """
        try:
            text = (self.shelf.root / bundle.INDEX).read_text(encoding="utf-8")
            inner, _ = frontmatter.split(text)
            fields = frontmatter.parse(inner or "").fields
        except (OSError, errors.Invalid):
            return ""
        return okf.plain(fields.get("okf_version"))

    def expand(self, principal: values.Principal, path: str) -> Excerpt:
        """Runs the expand step: the concepts a concept links to.

        Args:
            principal: The caller.
            path: The concept ID to start from.

        Returns:
            A line for each visible concept reached.

        Raises:
            groundwork.core.errors.Denial: The start is missing or
                hidden.
        """
        return self.steps.expand(path, self.visibility.view(principal))

    def joins(
        self, principal: values.Principal, tables: Sequence[str]
    ) -> Excerpt:
        """Runs the joins step: the path that connects some tables.

        Args:
            principal: The caller.
            tables: The tables to connect, the most wanted first.

        Returns:
            The path, through tables the caller sees, with each
            join's key pair; a table the caller does not see is
            reported as not found.
        """
        return self.steps.joins(tables, self.visibility.view(principal))

    def check(
        self, principal: values.Principal, source: str, statement: str
    ) -> Excerpt:
        """Runs the check step: whether a query compiles, as the caller.

        Args:
            principal: The caller.
            source: The configured name of a SQLite source.
            statement: The candidate query.

        Returns:
            "compiles", or the engine's message and the names it does
            not know. No row is read.

        Raises:
            groundwork.core.errors.Invalid: No source has that name,
                or it cannot compile a query without running it.
            groundwork.core.errors.Denial: No credentials can be
                issued for the caller.
        """
        target = self.sources.get(source)
        if target is None:
            raise errors.Invalid(f"no source named {source!r}")
        if not isinstance(target, sqlite.Sqlite):
            raise errors.Invalid(
                f"source {source!r} cannot compile a query without"
                " running it"
            )
        self.guard(principal, source, target, statement)
        credentials = self.issue(principal)
        return stepping.check(checker.Checker(target), statement, credentials)

    def context(
        self,
        principal: values.Principal,
        question: str,
        budget: int = BUDGET,
    ) -> Excerpt:
        """Runs the harness for a question: the context it needs.

        Args:
            principal: The caller.
            question: The question, in plain words.
            budget: The most whitespace tokens the excerpt may take,
                held within LEAST and MOST.

        Returns:
            The notes the harness gathers, in the order taken, then
            the schema of the tables they reach, with their keys
            and joins; only concepts and tables the caller sees,
            and nothing said of the rest.
        """
        return self.steps.context(
            question,
            self.visibility.view(principal),
            min(max(budget, LEAST), MOST),
        )

    # The method is named values, as the tool is, so it comes last:
    # the annotations of any method after it would read it, not the
    # values module.
    def values(self, principal: values.Principal, text: str) -> Excerpt:
        """Runs the values step: the columns that hold named values.

        Args:
            principal: The caller.
            text: A question or a phrase that names values.

        Returns:
            A line for each run of the text's words that a visible
            table's column lists among its values or holds in its
            recorded sample.
        """
        return self.steps.values(text, self.visibility.view(principal))
