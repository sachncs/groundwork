# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""A domain pack, read from its folder and checked before use.

A pack is how one system serves any industry: every domain rule lives
in its files, and this module only reads and validates them. The rest
of Groundwork reads a loaded Pack through typed views and never opens
pack files itself. The layout is fixed:

    <name>/
      pack.yaml           name, version, sources and taxonomies
      glossary/*.md       OKF concepts for the domain's terms
      documents/<kind>/   optional; one folder per document kind
        schema.json       the extraction output schema
        locate.yaml       cues for finding the relevant pages
        normalize.yaml    units, signs, periods and line mappings
        checks.sql        SQL assertions over the loaded facts
      metrics/            optional; <metric>.md, .sql, .attest.sql
      evaluation/         judges.yaml, adversaries.yaml, mutations.yaml
      sensitivity.yaml    what must never enter the bundle or prompts

sensitivity.yaml is read into typed rules: column names to mark
sensitive, named patterns to redact from any text sent to a model,
globs of assets to treat as restricted, and BigQuery row access
policies. A policy names the role that may read; who holds the role
is configuration, never the pack's.

Any missing or unknown piece raises errors.Invalid.

Example:
    >>> sorted(parameters("SELECT @end, @basis -- not @this"))
    ['basis', 'end']
    >>> rules = sensitivity({"patterns": [{"name": "pan",
    ...                                    "regex": "[A-Z]{5}[0-9]{4}"}]})
    >>> rules.patterns[0].name, rules.columns
    ('pan', ())
"""

import dataclasses
import json
import pathlib
import re
from collections.abc import Mapping

import yaml

from groundwork.core import errors

PIECES = frozenset(
    {
        "pack.yaml",
        "glossary",
        "documents",
        "metrics",
        "evaluation",
        "sensitivity.yaml",
    }
)
REQUIRED = ("pack.yaml", "glossary", "evaluation", "sensitivity.yaml")
FILES = frozenset(
    {"schema.json", "locate.yaml", "normalize.yaml", "checks.sql"}
)
SUITES = ("judges", "adversaries", "mutations")
KEYS = frozenset({"name", "version", "description", "sources", "taxonomies"})
RULES = frozenset({"columns", "patterns", "restricted", "policies"})
PATTERN = frozenset({"name", "regex"})
RESTRICTION = frozenset({"asset", "reason"})
POLICY = frozenset({"name", "table", "filter", "readers"})
TABLE = re.compile(r"^[a-z]+\.[a-z]+$")
SUFFIXES = (".md", ".sql", ".attest.sql")
KIND = "Attested Computation"
WORD = re.compile(r"^[a-z]+$")
PARAMETER = re.compile(r"(?<![@\w])@([A-Za-z]\w*)")
COMMENT = re.compile(r"--[^\n]*")
FENCE = "---"


@dataclasses.dataclass(frozen=True, slots=True)
class Parameter:
    """One parameter a metric's computation takes.

    Attributes:
        name: The parameter name, used as @name in the SQL.
        kind: The declared type, such as "string" or "date".
        required: True when a caller must supply it.
    """

    name: str
    kind: str
    required: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class Kind:
    """The rules for one kind of document, such as a statement.

    Attributes:
        name: The kind's folder name.
        schema: The extraction output schema, as parsed JSON.
        cues: The page-locating cues from locate.yaml.
        rules: The normalization rules from normalize.yaml.
        checks: The SQL assertions from checks.sql.
    """

    name: str
    schema: Mapping[str, object]
    cues: Mapping[str, object]
    rules: Mapping[str, object]
    checks: str


@dataclasses.dataclass(frozen=True, slots=True)
class Metric:
    """A certified computation with the attester that proves it.

    Attributes:
        name: The metric's file stem.
        concept: The path of its OKF concept file.
        runtime: Where it runs, such as "bigquery".
        computation: The SQL that computes the result.
        attester: The SQL that proves the result may be trusted.
        parameters: The parameters both statements take.
    """

    name: str
    concept: pathlib.Path
    runtime: str
    computation: str
    attester: str
    parameters: tuple[Parameter, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Evaluation:
    """The pack's settings for the evaluation harness.

    Attributes:
        judges: Which judge scores which question tags.
        adversaries: The domain's attack probes.
        mutations: The domain's deliberate defects for self-tests.
    """

    judges: tuple[Mapping[str, object], ...]
    adversaries: tuple[Mapping[str, object], ...]
    mutations: tuple[Mapping[str, object], ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Pattern:
    """Text that must never reach a model or the bundle.

    Attributes:
        name: The pattern's one-word name, shown where text was
            redacted.
        regex: The regular expression that finds the text; it never
            matches empty text.
    """

    name: str
    regex: str


@dataclasses.dataclass(frozen=True, slots=True)
class Restriction:
    """Assets whose rows are restricted, so no value is ever read.

    Attributes:
        asset: A shell-style glob matched against asset names, such
            as "*.ledger.facts".
        reason: Why the rows are restricted, for people.
    """

    asset: str
    reason: str


@dataclasses.dataclass(frozen=True, slots=True)
class Policy:
    """A BigQuery row access policy the pack asks for.

    Attributes:
        name: The policy's one-word name.
        table: The table it guards, as dataset.table.
        filter: The SQL condition a granted reader's rows meet.
        readers: The one-word role granted the rows; configuration
            names the principals who hold it.
    """

    name: str
    table: str
    filter: str
    readers: str


@dataclasses.dataclass(frozen=True, slots=True)
class Sensitivity:
    """What must never enter the bundle or a prompt.

    Attributes:
        columns: Column-name patterns to treat as sensitive.
        patterns: Text to redact before any text reaches a model.
        restricted: Assets to treat as restricted.
        policies: Row access policies for the ledger.
    """

    columns: tuple[str, ...] = ()
    patterns: tuple[Pattern, ...] = ()
    restricted: tuple[Restriction, ...] = ()
    policies: tuple[Policy, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Pack:
    """A loaded, validated domain pack.

    Build one with Pack.load; the constructor does no checking.

    Attributes:
        root: The pack folder.
        name: The pack name, equal to the folder name.
        version: The pack version.
        sources: The source kinds the pack expects.
        taxonomies: The taxonomies its lines map to.
        glossary: The paths of its glossary concepts.
        documents: The document kinds, by name.
        metrics: The metrics, by name.
        evaluation: The evaluation settings.
        sensitivity: What must never enter the bundle or prompts.
    """

    root: pathlib.Path
    name: str
    version: str
    sources: tuple[str, ...]
    taxonomies: tuple[str, ...]
    glossary: tuple[pathlib.Path, ...]
    documents: Mapping[str, Kind]
    metrics: Mapping[str, Metric]
    evaluation: Evaluation
    sensitivity: Sensitivity

    @classmethod
    def load(cls, path: pathlib.Path | str) -> "Pack":
        """Reads and validates the pack in a folder.

        Args:
            path: The pack folder.

        Returns:
            The loaded pack.

        Raises:
            groundwork.core.errors.Invalid: A piece is missing,
                unknown or malformed.
        """
        root = pathlib.Path(path)
        if not root.is_dir():
            raise errors.Invalid(f"{root}: not a pack folder")
        names = {entry.name for entry in visible(root)}
        unknown = sorted(names - PIECES)
        if unknown:
            raise errors.Invalid(f"{root}: unknown pieces {unknown}")
        missing = [piece for piece in REQUIRED if piece not in names]
        if missing:
            raise errors.Invalid(f"{root}: missing pieces {missing}")
        manifest = mapping(read(root / "pack.yaml"), "pack.yaml")
        check(manifest, root.name)
        return cls(
            root=root,
            name=str(manifest["name"]),
            version=str(manifest["version"]),
            sources=strings(manifest.get("sources", []), "sources"),
            taxonomies=strings(manifest.get("taxonomies", []), "taxonomies"),
            glossary=glossary(root / "glossary"),
            documents=documents(root / "documents"),
            metrics=metrics(root / "metrics"),
            evaluation=evaluation(root / "evaluation"),
            sensitivity=sensitivity(read(root / "sensitivity.yaml")),
        )


def visible(folder: pathlib.Path) -> list[pathlib.Path]:
    """Lists a folder's entries, skipping hidden ones.

    Args:
        folder: The folder to list.

    Returns:
        The entries, sorted by name.
    """
    return sorted(
        entry for entry in folder.iterdir() if not entry.name.startswith(".")
    )


def read(path: pathlib.Path) -> object:
    """Parses one YAML file.

    Args:
        path: The file.

    Returns:
        The parsed document.

    Raises:
        groundwork.core.errors.Invalid: The file is missing or is
            not valid YAML.
    """
    if not path.is_file():
        raise errors.Invalid(f"{path}: missing")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise errors.Invalid(f"{path}: {error}") from error


def mapping(node: object, where: str) -> Mapping[str, object]:
    """Checks that a parsed node is a mapping with text keys.

    Args:
        node: The parsed node.
        where: Where the node came from, for messages.

    Returns:
        The node, typed as a mapping.

    Raises:
        groundwork.core.errors.Invalid: The node is not a mapping.
    """
    if not isinstance(node, dict) or not all(
        isinstance(key, str) for key in node
    ):
        raise errors.Invalid(f"{where}: expected a mapping")
    return node


def strings(node: object, where: str) -> tuple[str, ...]:
    """Checks that a parsed node is a list of text.

    Args:
        node: The parsed node.
        where: Where the node came from, for messages.

    Returns:
        The text values, in order.

    Raises:
        groundwork.core.errors.Invalid: The node is not a list of
            text.
    """
    if not isinstance(node, list) or not all(
        isinstance(entry, str) for entry in node
    ):
        raise errors.Invalid(f"{where}: expected a list of text")
    return tuple(node)


def check(manifest: Mapping[str, object], folder: str) -> None:
    """Checks the keys and name of a pack manifest.

    Args:
        manifest: The parsed pack.yaml.
        folder: The pack folder's name, which the name must equal.

    Raises:
        groundwork.core.errors.Invalid: A key is unknown or missing,
            or the name does not match the folder.
    """
    unknown = sorted(set(manifest) - KEYS)
    if unknown:
        raise errors.Invalid(f"pack.yaml: unknown keys {unknown}")
    for key in ("name", "version"):
        if not manifest.get(key):
            raise errors.Invalid(f"pack.yaml: missing {key}")
    name = manifest["name"]
    if name != folder:
        raise errors.Invalid(f"pack.yaml: name {name!r} is not {folder!r}")


def frontmatter(path: pathlib.Path) -> Mapping[str, object]:
    """Parses the YAML frontmatter of an OKF concept file.

    Args:
        path: The Markdown file.

    Returns:
        The frontmatter keys and values.

    Raises:
        groundwork.core.errors.Invalid: The file has no frontmatter,
            or it lacks a type or title.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != FENCE:
        raise errors.Invalid(f"{path}: no frontmatter")
    try:
        close = lines.index(FENCE, 1)
    except ValueError as error:
        raise errors.Invalid(f"{path}: unclosed frontmatter") from error
    try:
        node = yaml.safe_load("\n".join(lines[1:close]))
    except yaml.YAMLError as error:
        raise errors.Invalid(f"{path}: {error}") from error
    header = mapping(node, str(path))
    for key in ("type", "title"):
        if not header.get(key):
            raise errors.Invalid(f"{path}: frontmatter lacks {key}")
    return header


def parameters(statement: str) -> frozenset[str]:
    """Lists the query parameters a SQL statement uses.

    Comments are ignored, and so are system variables such as @@x.

    Args:
        statement: The SQL text.

    Returns:
        The parameter names, without the @.
    """
    return frozenset(PARAMETER.findall(COMMENT.sub("", statement)))


def glossary(folder: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Validates the glossary folder and lists its concepts.

    Args:
        folder: The glossary folder.

    Returns:
        The concept file paths, sorted.

    Raises:
        groundwork.core.errors.Invalid: The folder is empty or holds
            something other than one-word Markdown concepts.
    """
    if not folder.is_dir():
        raise errors.Invalid(f"{folder}: not a folder")
    concepts = visible(folder)
    if not concepts:
        raise errors.Invalid(f"{folder}: no concepts")
    for concept in concepts:
        if concept.suffix != ".md" or not WORD.match(concept.stem):
            raise errors.Invalid(f"{concept}: not a one-word concept")
        frontmatter(concept)
    return tuple(concepts)


def documents(folder: pathlib.Path) -> Mapping[str, Kind]:
    """Validates and reads every document kind, if any.

    Args:
        folder: The documents folder, which may be absent.

    Returns:
        The document kinds, by name.

    Raises:
        groundwork.core.errors.Invalid: A kind is not a folder, or
            its files are missing, unknown or malformed.
    """
    if not folder.exists():
        return {}
    if not folder.is_dir():
        raise errors.Invalid(f"{folder}: not a folder")
    kinds: dict[str, Kind] = {}
    for entry in visible(folder):
        if not entry.is_dir() or not WORD.match(entry.name):
            raise errors.Invalid(f"{entry}: not a one-word kind folder")
        names = {child.name for child in visible(entry)}
        if names != FILES:
            raise errors.Invalid(
                f"{entry}: expected {sorted(FILES)}, found {sorted(names)}"
            )
        try:
            schema = json.loads(
                (entry / "schema.json").read_text(encoding="utf-8")
            )
        except json.JSONDecodeError as error:
            raise errors.Invalid(f"{entry}/schema.json: {error}") from error
        checks = (entry / "checks.sql").read_text(encoding="utf-8")
        if not COMMENT.sub("", checks).strip():
            raise errors.Invalid(f"{entry}/checks.sql: no assertions")
        kinds[entry.name] = Kind(
            name=entry.name,
            schema=mapping(schema, f"{entry}/schema.json"),
            cues=mapping(read(entry / "locate.yaml"), "locate.yaml"),
            rules=mapping(read(entry / "normalize.yaml"), "normalize.yaml"),
            checks=checks,
        )
    return kinds


def metrics(folder: pathlib.Path) -> Mapping[str, Metric]:
    """Validates and reads every metric, if any.

    Args:
        folder: The metrics folder, which may be absent.

    Returns:
        The metrics, by name.

    Raises:
        groundwork.core.errors.Invalid: A metric lacks its concept,
            computation or attester, or a file is unknown.
    """
    if not folder.exists():
        return {}
    if not folder.is_dir():
        raise errors.Invalid(f"{folder}: not a folder")
    groups: dict[str, set[str]] = {}
    for entry in visible(folder):
        stem = entry.name.split(".")[0]
        suffix = entry.name[len(stem) :]
        if not entry.is_file() or suffix not in SUFFIXES:
            raise errors.Invalid(f"{entry}: not a metric file")
        if not WORD.match(stem):
            raise errors.Invalid(f"{entry}: not a one-word metric")
        groups.setdefault(stem, set()).add(suffix)
    found: dict[str, Metric] = {}
    for stem, suffixes in sorted(groups.items()):
        missing = sorted(set(SUFFIXES) - suffixes)
        if missing:
            raise errors.Invalid(f"{folder}/{stem}: missing {missing}")
        found[stem] = metric(folder, stem)
    return found


def metric(folder: pathlib.Path, stem: str) -> Metric:
    """Reads one metric and checks its concept against its SQL.

    Args:
        folder: The metrics folder.
        stem: The metric's name.

    Returns:
        The metric.

    Raises:
        groundwork.core.errors.Invalid: The concept is not an attested
            computation, names the wrong files, or its parameters do
            not match those the SQL uses.
    """
    concept = folder / f"{stem}.md"
    header = frontmatter(concept)
    if header["type"] != KIND:
        raise errors.Invalid(f"{concept}: type must be {KIND!r}")
    runtime = header.get("runtime")
    if not isinstance(runtime, str) or not runtime:
        raise errors.Invalid(f"{concept}: runtime is required")
    if header.get("computation") != f"{stem}.sql":
        raise errors.Invalid(f"{concept}: computation must be {stem}.sql")
    attester = mapping(header.get("attester"), f"{concept}: attester")
    if attester.get("resource") != f"{stem}.attest.sql":
        raise errors.Invalid(f"{concept}: attester must be {stem}.attest.sql")
    declared = arguments(header.get("parameters", []), str(concept))
    names = frozenset(parameter.name for parameter in declared)
    computation = (folder / f"{stem}.sql").read_text(encoding="utf-8")
    proof = (folder / f"{stem}.attest.sql").read_text(encoding="utf-8")
    if parameters(computation) != names:
        raise errors.Invalid(
            f"{concept}: parameters {sorted(names)} differ from"
            f" {sorted(parameters(computation))} in {stem}.sql"
        )
    if not parameters(proof) <= names:
        raise errors.Invalid(
            f"{concept}: {stem}.attest.sql uses undeclared parameters"
        )
    return Metric(
        name=stem,
        concept=concept,
        runtime=runtime,
        computation=computation,
        attester=proof,
        parameters=declared,
    )


def arguments(node: object, where: str) -> tuple[Parameter, ...]:
    """Reads the parameter list of a metric concept.

    Args:
        node: The parsed "parameters" frontmatter value.
        where: The concept path, for messages.

    Returns:
        The parameters, in declared order.

    Raises:
        groundwork.core.errors.Invalid: The list is malformed or a
            name is not one word.
    """
    if not isinstance(node, list):
        raise errors.Invalid(f"{where}: parameters must be a list")
    found: list[Parameter] = []
    for entry in node:
        fields = mapping(entry, f"{where}: parameter")
        name, kind = fields.get("name"), fields.get("type")
        if not isinstance(name, str) or not WORD.match(name):
            raise errors.Invalid(f"{where}: parameter {name!r} not a word")
        if not isinstance(kind, str) or not kind:
            raise errors.Invalid(f"{where}: parameter {name} lacks a type")
        found.append(Parameter(name, kind, fields.get("required") is True))
    return tuple(found)


def evaluation(folder: pathlib.Path) -> Evaluation:
    """Validates and reads the evaluation settings.

    Args:
        folder: The evaluation folder.

    Returns:
        The evaluation settings.

    Raises:
        groundwork.core.errors.Invalid: A suite file is missing or
            unknown, or is not a list of named entries.
    """
    if not folder.is_dir():
        raise errors.Invalid(f"{folder}: not a folder")
    names = {entry.name for entry in visible(folder)}
    expected = {f"{suite}.yaml" for suite in SUITES}
    if names != expected:
        raise errors.Invalid(
            f"{folder}: expected {sorted(expected)}, found {sorted(names)}"
        )
    judges, adversaries, mutations = (
        suite(folder / f"{name}.yaml", name) for name in SUITES
    )
    return Evaluation(judges, adversaries, mutations)


def suite(path: pathlib.Path, key: str) -> tuple[Mapping[str, object], ...]:
    """Reads one evaluation file: a key holding named entries.

    Args:
        path: The YAML file.
        key: The single top-level key it must hold.

    Returns:
        The entries, in file order.

    Raises:
        groundwork.core.errors.Invalid: The file is not a single key
            holding a list of entries that each have a one-word name.
    """
    document = mapping(read(path), str(path))
    entries = document.get(key)
    if set(document) != {key} or not isinstance(entries, list):
        raise errors.Invalid(f"{path}: expected one list under {key!r}")
    found: list[Mapping[str, object]] = []
    for entry in entries:
        fields = mapping(entry, str(path))
        name = fields.get("name")
        if not isinstance(name, str) or not WORD.match(name):
            raise errors.Invalid(f"{path}: entry name {name!r} not a word")
        found.append(fields)
    return tuple(found)


def listing(
    node: object, key: str, allowed: frozenset[str]
) -> list[Mapping[str, str]]:
    """Reads one sensitivity list of entries with exactly some keys.

    Args:
        node: The parsed list, or None when absent.
        key: The list's key, for messages.
        allowed: The keys every entry must hold, and no others.

    Returns:
        The entries, in file order; every value is non-empty text.

    Raises:
        groundwork.core.errors.Invalid: The list or an entry is
            malformed.
    """
    where = f"sensitivity.yaml: {key}"
    if node is None:
        return []
    if not isinstance(node, list):
        raise errors.Invalid(f"{where}: expected a list")
    found: list[Mapping[str, str]] = []
    for entry in node:
        fields = mapping(entry, where)
        if set(fields) != allowed:
            raise errors.Invalid(f"{where}: keys must be {sorted(allowed)}")
        if not all(
            isinstance(value, str) and value.strip()
            for value in fields.values()
        ):
            raise errors.Invalid(f"{where}: every value must be text")
        found.append({name: str(value) for name, value in fields.items()})
    return found


def pattern(fields: Mapping[str, str]) -> Pattern:
    """Checks one redaction pattern.

    Args:
        fields: The entry's name and regex.

    Returns:
        The pattern.

    Raises:
        groundwork.core.errors.Invalid: The name is not one word, or
            the regex does not compile or matches empty text.
    """
    name, regex = fields["name"], fields["regex"]
    if not WORD.match(name):
        raise errors.Invalid(f"sensitivity.yaml: pattern {name!r} not a word")
    try:
        compiled = re.compile(regex)
    except re.error as error:
        raise errors.Invalid(f"sensitivity.yaml: {name}: {error}") from error
    if compiled.search("") is not None:
        raise errors.Invalid(f"sensitivity.yaml: {name} matches empty text")
    return Pattern(name=name, regex=regex)


def policy(fields: Mapping[str, str]) -> Policy:
    """Checks one row access policy.

    Args:
        fields: The entry's name, table, filter and readers.

    Returns:
        The policy.

    Raises:
        groundwork.core.errors.Invalid: The name or readers is not one
            word, the table is not dataset.table, or the filter holds
            more than one statement.
    """
    name = fields["name"]
    where = f"sensitivity.yaml: policy {name!r}"
    if not WORD.match(name) or not WORD.match(fields["readers"]):
        raise errors.Invalid(f"{where}: name and readers must be words")
    if not TABLE.match(fields["table"]):
        raise errors.Invalid(f"{where}: table must be dataset.table")
    if ";" in fields["filter"]:
        raise errors.Invalid(f"{where}: the filter is one condition")
    return Policy(
        name=name,
        table=fields["table"],
        filter=fields["filter"].strip(),
        readers=fields["readers"],
    )


def sensitivity(node: object) -> Sensitivity:
    """Validates and reads sensitivity.yaml.

    Args:
        node: The parsed file.

    Returns:
        The typed rules.

    Raises:
        groundwork.core.errors.Invalid: A key is unknown, a list is
            malformed, a pattern is not a usable regex, a policy is
            malformed, or two policies share a name.
    """
    fields = mapping(node, "sensitivity.yaml")
    unknown = sorted(set(fields) - RULES)
    if unknown:
        raise errors.Invalid(f"sensitivity.yaml: unknown keys {unknown}")
    columns = strings(fields.get("columns", []), "sensitivity.yaml: columns")
    if not all(column.strip() for column in columns):
        raise errors.Invalid("sensitivity.yaml: a column is empty")
    policies = tuple(
        policy(entry)
        for entry in listing(fields.get("policies"), "policies", POLICY)
    )
    names = [entry.name for entry in policies]
    if len(set(names)) != len(names):
        raise errors.Invalid("sensitivity.yaml: policy names repeat")
    return Sensitivity(
        columns=columns,
        patterns=tuple(
            pattern(entry)
            for entry in listing(fields.get("patterns"), "patterns", PATTERN)
        ),
        restricted=tuple(
            Restriction(asset=entry["asset"], reason=entry["reason"])
            for entry in listing(
                fields.get("restricted"), "restricted", RESTRICTION
            )
        ),
        policies=policies,
    )
