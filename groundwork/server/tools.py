# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Tools: what the server answers, for one caller at a time.

Each tool runs as its caller. Search, concept and related show only
the concepts the caller may see; a hidden concept is reported exactly
as a missing one, so its existence never leaks. Within what the
caller sees, trust orders and labels concepts but never drops them.

Data comes only from the caller's own credentials. query hands a
statement to the named source; metric runs an Attested Computation's
SQL and then its attester, both with bound parameters, and reports
whether the attestation passed.

This module knows nothing of MCP; server.py adapts it to a transport.

Typical use:

    >>> import pathlib
    >>> import tempfile
    >>> from groundwork.bundle import bundle
    >>> from groundwork.core import values
    >>> from groundwork.retrieval import search
    >>> from groundwork.server import access
    >>> from groundwork.server import tools
    >>> pat = values.Concept(path="glossary/pat", kind="Reference",
    ...                      title="Profit after tax")
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     shelf = bundle.Bundle(pathlib.Path(folder))
    ...     shelf.publish([pat])
    ...     kit = tools.Tools(search.Search(shelf.load()), shelf, {}, None,
    ...                       values.Limits(), access.Access({}, None))
    ...     ada = values.Principal(name="ada@example.com")
    ...     [hit.path for hit in kit.search(ada, "profit")]
    ['glossary/pat']
"""

import dataclasses
import hashlib
import pathlib
from collections.abc import Collection, Mapping

from groundwork.bundle import bundle
from groundwork.bundle import frontmatter
from groundwork.bundle import links
from groundwork.bundle import okf
from groundwork.bundle import trust
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.retrieval import search
from groundwork.server import access
from groundwork.server import parameters

KIND = "Attested Computation"
RUNTIME = "bigquery"
LIMIT = 50
SCRIPT = ".sql"

# Inside Tools the name search is a method, so annotations there name
# the retrieval types through these aliases.
Hits = list[search.Hit]
Relations = list[search.Relation]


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
        limits: The caps every data call obeys.
        visibility: Decides which concepts exist for a caller.
        sha: The SHA-256 of the bundle's files at startup.
    """

    def __init__(
        self,
        engine: search.Search,
        shelf: bundle.Bundle,
        sources: Mapping[str, seams.Source],
        credentials: seams.Credentials | None,
        limits: values.Limits,
        visibility: access.Access,
    ) -> None:
        """Creates the tools and hashes the bundle.

        Args:
            engine: Finds concepts; built from the bundle's concepts.
            shelf: The bundle.
            sources: Each configured source, by name.
            credentials: Issues a caller's Google credentials; None
                refuses every data call.
            limits: The caps every data call obeys.
            visibility: Decides which concepts exist for a caller.
        """
        self.engine = engine
        self.shelf = shelf
        self.sources = dict(sources)
        self.credentials = credentials
        self.limits = limits
        self.visibility = visibility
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
                exceed a limit.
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
        receipt = executor.run(
            computation,
            parameters.used(bound, computation),
            credentials,
            self.limits,
        )
        receipts = [receipt]
        attested = False
        if attester is not None:
            check = executor.run(
                attester,
                parameters.used(bound, attester),
                credentials,
                self.limits,
            )
            receipts.append(check)
            attested = bool(runtime) and passes(check)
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
                or exceed a limit.
        """
        target = self.sources.get(source)
        if target is None:
            raise errors.Invalid(f"no source named {source!r}")
        return target.query(statement, self.issue(principal), self.limits)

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
