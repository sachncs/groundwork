# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Main: the groundwork command and its thirteen sub-commands.

Each command reads groundwork.yaml, asks the wiring for what it needs
and tells one part of the story: init writes the configuration,
preflight checks each source's access, build drafts concepts with the
packs, verify records a review, watch reconciles and pushes a branch,
extract reads statements from Cloud Storage, serve answers over MCP,
evaluate runs the harness and its self-test, evolve explains the
failures and deploy ships what the gate admits. bridge needs no
configuration: it scores, with no model, whether definitions help
retrieval find the columns a corpus's held-out questions read. solve
has the configured agent model write SQL for those questions through
each arm and rules on the rows it returns, and smoke asks a few of
them of the served product, through the real MCP server.

Exit codes: 0 when the command succeeded, 1 when a check failed, and
2 for a usage or configuration error. A Groundwork error is printed
as one line, never as a traceback.

Typical use:

    >>> from groundwork.cli import main
    >>> main.parser().parse_args(["build", "--source", "ledger"]).source
    'ledger'
    >>> sorted(main.COMMANDS)[:3]
    ['bridge', 'build', 'deploy']
"""

import argparse
import dataclasses
import datetime
import os
import pathlib
import shlex
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence

from groundwork.build import drafts
from groundwork.build import verify as reviews
from groundwork.bundle import bundle as bundles
from groundwork.cli import evidence
from groundwork.cli import selftest
from groundwork.cli import smoke as smokes
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation import audits
from groundwork.evaluation import harness as harnesses
from groundwork.evaluation import plan as plans
from groundwork.evaluation import report
from groundwork.evaluation import sensitivity
from groundwork.evaluation.agents import paraphrase
from groundwork.evaluation.arms import adk
from groundwork.evaluation.bridge import accuracy
from groundwork.evaluation.bridge import agent
from groundwork.evaluation.bridge import context
from groundwork.evaluation.bridge import corpus as corpora
from groundwork.evaluation.bridge import determinism
from groundwork.evaluation.bridge import execution
from groundwork.evaluation.bridge import harness as bridging
from groundwork.evaluation.bridge import haystack
from groundwork.evaluation.bridge import memo
from groundwork.evaluation.bridge import report as tables
from groundwork.evaluation.bridge import shelves
from groundwork.evaluation.bridge import solving
from groundwork.evaluation.families import generator
from groundwork.evolve import report as lessons
from groundwork.packs import pack
from groundwork.release import archive
from groundwork.release import gate
from groundwork.retrieval import outline
from groundwork.settings import config
from groundwork.settings import template
from groundwork.watch import drift
from groundwork.watch import watcher

CONFIG = "groundwork.yaml"
RUNS = pathlib.Path("runs")
REPLIES = pathlib.Path(".groundwork/cache/replies")
EVERY = 20
STAMP = "%Y%m%dT%H%M%SZ"
WRITE = "DELETE FROM `{}` WHERE FALSE"
USAGE = 2
FAILED = 1

HELP = (
    ("init", "write groundwork.yaml"),
    ("preflight", "check read access, refused writes and counts"),
    ("build", "draft concepts from the sources"),
    ("verify", "record a person's review of concepts"),
    ("watch", "reconcile the bundle with its sources"),
    ("extract", "read statement documents into the ledger"),
    ("serve", "serve the bundle over MCP"),
    ("evaluate", "run the evaluation harness"),
    ("evolve", "explain a run's development failures"),
    ("deploy", "ship a release the gate admits"),
    ("bridge", "score definitions against a corpus's held-out questions"),
    ("solve", "have the agent model write SQL for held-out questions"),
    ("smoke", "ask held-out questions of the served product"),
)

Command = Callable[[argparse.Namespace, wiring.Overrides], int]


def parser() -> argparse.ArgumentParser:
    """Describes the command line.

    Returns:
        The parser, with one sub-parser per command.
    """
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--config", default=CONFIG, help="the configuration file"
    )
    top = argparse.ArgumentParser(
        prog="groundwork",
        description="A semantic layer that agents query through MCP.",
    )
    commands = top.add_subparsers(dest="command", required=True)
    for name, words in HELP:
        commands.add_parser(name, parents=[shared], help=words)
    for name in ("preflight", "build", "watch"):
        commands.choices[name].add_argument("--source", help="a source")
    command = commands.choices["watch"]
    command.add_argument("target", nargs="?", help="a source's name")
    command.add_argument("--asset", help="reconcile only this asset")
    command = commands.choices["verify"]
    command.add_argument("concepts", nargs="+", help="concept IDs")
    command.add_argument("--reviewer", required=True, help="who reviewed")
    command = commands.choices["extract"]
    command.add_argument("collection", nargs="?", help="a collection")
    command = commands.choices["evaluate"]
    command.add_argument("--plan", help="the evaluation plan file")
    command.add_argument(
        "--split", choices=[split.value for split in values.Split]
    )
    command = commands.choices["evolve"]
    command.add_argument("--run", required=True, help="a run folder")
    command = commands.choices["deploy"]
    command.add_argument("report", help="the run's evidence or folder")
    command.add_argument("--previous", help="the deployed run's evidence")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="run them")
    mode.add_argument("--dry", action="store_true", help="only print")
    span(commands.choices["bridge"])
    reach(commands.choices["solve"])
    command = commands.choices["smoke"]
    command.add_argument("corpus", help="the corpus folder")
    command.add_argument("--database", required=True, help="a database")
    command.add_argument(
        "--limit",
        type=int,
        default=smokes.LIMIT,
        help="how many sound questions to ask",
    )
    command.add_argument(
        "--history",
        choices=smokes.MODES,
        default=bridging.FULL,
        help="the history the served bundle is built from",
    )
    command.add_argument(
        "--timeout",
        type=float,
        default=adk.TIMEOUT,
        help="the most seconds one conversation may take",
    )
    command.add_argument(
        "--out", help="the output folder; runs/smoke-<time> by default"
    )
    return top


def reach(command: argparse.ArgumentParser) -> None:
    """Describes the solve command's arguments.

    Args:
        command: The solve sub-parser; arguments are added to it.
    """
    command.add_argument("corpus", help="the corpus folder")
    command.add_argument(
        "--arm",
        action="append",
        choices=solving.ARMS,
        help="an arm to ask through; all but agent by default",
    )
    command.add_argument(
        "--history",
        action="append",
        choices=bridging.MODES,
        help="a history condition of the arms that mine; all by default",
    )
    command.add_argument(
        "--database", action="append", help="a database; all by default"
    )
    command.add_argument(
        "--renamed",
        action="store_true",
        help="also ask the bare, bridge and harness arms on renamed copies",
    )
    command.add_argument(
        "--limit",
        type=int,
        default=0,
        help="the most questions per database; all by default",
    )
    command.add_argument(
        "--budget",
        type=int,
        default=context.BUDGET,
        help="the tokens every arm's notes share, and its schema's"
        " under --schema found",
    )
    command.add_argument(
        "--steps",
        type=int,
        default=agent.STEPS,
        help="the most tool calls the agent arm makes per question",
    )
    haystacks(command)
    command.add_argument(
        "--deadline",
        type=float,
        default=execution.DEADLINE,
        help="the most seconds a query may run",
    )
    command.add_argument("--seed", type=int, default=7, help="the seed")
    command.add_argument(
        "--resamples", type=int, default=2000, help="bootstrap resamples"
    )
    command.add_argument(
        "--cache",
        default=str(REPLIES),
        help="where model replies are kept, so a rerun resumes",
    )
    command.add_argument(
        "--repeat",
        type=int,
        default=0,
        help="ask this many sampled prompts again, past the cache, and"
        " report the share of identical replies",
    )
    command.add_argument(
        "--out", help="the output folder; runs/solve-<time> by default"
    )


def span(command: argparse.ArgumentParser) -> None:
    """Describes the bridge command's arguments.

    Args:
        command: The bridge sub-parser; arguments are added to it.
    """
    command.add_argument("corpus", help="the corpus folder")
    command.add_argument(
        "--arm",
        action="append",
        choices=shelves.ARMS,
        help="an arm to score; all three by default",
    )
    command.add_argument(
        "--history",
        action="append",
        choices=bridging.MODES,
        help="a history condition; all three by default",
    )
    command.add_argument(
        "--database", action="append", help="a database; all by default"
    )
    command.add_argument(
        "--haystack", action="store_true", help="rebuild with decoys"
    )
    command.add_argument(
        "--budget",
        action="append",
        type=int,
        help="a token budget every arm's context is scored within;"
        " 1000 and 2000 by default",
    )
    haystacks(command)
    command.add_argument(
        "--replay", action="store_true", help="replay changes on a copy"
    )
    command.add_argument("--seed", type=int, default=7, help="the seed")
    command.add_argument(
        "--resamples", type=int, default=2000, help="bootstrap resamples"
    )
    command.add_argument(
        "--out", help="the output folder; runs/bridge-<time> by default"
    )


def haystacks(command: argparse.ArgumentParser) -> None:
    """Describes the schema and decoy arguments bridge and solve share.

    Args:
        command: The sub-parser; arguments are added to it.
    """
    command.add_argument(
        "--schema",
        choices=outline.SCHEMAS,
        default=outline.FULL,
        help="show every arm the whole schema free, or only what its"
        " retrieval found, counted in its budget",
    )
    command.add_argument(
        "--decoys",
        choices=haystack.KINDS,
        default="",
        help="ask among decoy columns of this kind, on a copy",
    )
    command.add_argument(
        "--scale",
        type=int,
        default=10,
        help="decoy columns per real column, with --decoys",
    )


def settle(arguments: argparse.Namespace) -> config.Config:
    """Loads the configuration the command names.

    Args:
        arguments: The parsed command line.

    Returns:
        The configuration.

    Raises:
        groundwork.core.errors.Invalid: The file is missing or invalid.
    """
    return config.load(arguments.config)


def environment(parts: wiring.Overrides) -> Mapping[str, str]:
    """Gives the environment secrets and runners read.

    Args:
        parts: The overrides.

    Returns:
        The overridden environment, or the process's own.
    """
    if parts.environ is not None:
        return parts.environ
    return dict(os.environ)


def clock(parts: wiring.Overrides) -> Callable[[], datetime.datetime]:
    """Gives the clock commands stamp their work with.

    Args:
        parts: The overrides.

    Returns:
        The overridden clock, or the current moment in UTC.
    """
    return parts.clock or wiring.now


def gather(
    settings: config.Config, parts: wiring.Overrides
) -> dict[str, seams.Source]:
    """Builds the sources, unless the overrides supply them.

    Args:
        settings: The configuration.
        parts: The overrides.

    Returns:
        Each source, by name.
    """
    if parts.sources is not None:
        return dict(parts.sources)
    return wiring.sources(
        settings, parts.plugins, parts.connect, parts.identity
    )


def select(
    found: Mapping[str, seams.Source], name: str | None
) -> dict[str, seams.Source]:
    """Keeps one source, or all of them.

    Args:
        found: The sources, by name.
        name: A source's name, or None for every one.

    Returns:
        The chosen sources, by name.

    Raises:
        groundwork.core.errors.Invalid: No source has the name.
    """
    if name is None:
        return dict(found)
    if name not in found:
        raise errors.Invalid(f"no source named {name!r}")
    return {name: found[name]}


def issuer(
    settings: config.Config, parts: wiring.Overrides
) -> seams.Credentials:
    """Builds the credentials data calls run with.

    Args:
        settings: The configuration.
        parts: The overrides.

    Returns:
        The overridden credentials, or those of the access mode.
    """
    if parts.credentials is not None:
        return parts.credentials
    return wiring.credentials(settings, environment(parts))


def running(parts: wiring.Overrides) -> object:
    """Gives the running identity's read-only credentials.

    Args:
        parts: The overrides.

    Returns:
        The overridden identity, or application default credentials.
    """
    return parts.identity if parts.identity is not None else wiring.adc()


def init(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Writes the starter configuration.

    Args:
        arguments: The parsed command line.
        parts: The overrides; unused.

    Returns:
        Zero.
    """
    del parts
    template.write(arguments.config)
    print(f"wrote {arguments.config}")
    return 0


def refuses(
    entry: seams.Source, asset: values.Asset, identity: object
) -> bool:
    """Checks that a source refuses a harmless write.

    Args:
        entry: The source.
        asset: The asset the write names.
        identity: The credentials the write is tried with.

    Returns:
        True when the source refused it as a breach.
    """
    try:
        entry.query(WRITE.format(asset.name), identity, values.Limits(rows=1))
    except errors.Breach:
        return True
    except errors.Error:
        return False
    return False


def check(name: str, entry: seams.Source, identity: object) -> bool:
    """Checks one source as the running identity, and reports it.

    Args:
        name: The source's name.
        entry: The source.
        identity: The running identity's credentials.

    Returns:
        True when the identity can read a sample asset and the source
        refuses a write.
    """
    try:
        assets = entry.survey()
    except errors.Error as error:
        print(f"{name}: the survey failed: {error}")
        return False
    if not assets:
        print(f"{name}: no assets found")
        return False
    sample = assets[0]
    try:
        readable = entry.authorize(sample, identity)
    except errors.Error:
        readable = False
    refused = refuses(entry, sample, identity)
    calls = sum(len(drafts.batches(asset.columns)) or 1 for asset in assets)
    read = "granted" if readable else "DENIED"
    write = "refused" if refused else "NOT REFUSED"
    print(
        f"{name}: {len(assets)} assets, about {calls} writer calls;"
        f" read {read} on {sample.name}; write {write}"
    )
    return readable and refused


def preflight(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Checks each source: read access, a refused write, asset counts.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero when every source passed, else one.
    """
    settings = settle(arguments)
    chosen = select(gather(settings, parts), arguments.source)
    identity = running(parts)
    passed = [check(name, entry, identity) for name, entry in chosen.items()]
    return 0 if all(passed) else FAILED


def build(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Drafts concepts from the sources into the bundle.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero when the build was clean, else one.
    """
    settings = settle(arguments)
    found = gather(settings, parts)
    loaded = wiring.packs(settings, parts.packs or wiring.PACKS)
    author = wiring.redact(
        parts.writer or wiring.writer(settings), loaded.values()
    )
    made = wiring.builder(
        settings,
        found,
        author,
        wiring.shelf(settings),
        clock(parts),
        tuple(loaded.values()),
    )
    result = made.build(arguments.source, clock(parts)())
    print(
        f"wrote {len(result.written)} concepts, kept {len(result.kept)},"
        f" {result.metrics} draft metrics, {result.calls} writer calls"
    )
    for failure in result.failures:
        print(
            f"failed: {failure.source} {failure.asset} {failure.step}:"
            f" {failure.message}"
        )
    for problem in result.problems:
        print(f"{problem.severity.value}: {problem.path}: {problem.message}")
    return 0 if result.clean() else FAILED


def verify(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Records a person's review of the named concepts.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero.
    """
    settings = settle(arguments)
    done = reviews.verify(
        wiring.shelf(settings),
        arguments.concepts,
        arguments.reviewer,
        clock(parts)(),
    )
    for concept in done:
        print(f"verified {concept.path} as human:{arguments.reviewer}")
    return 0


def tally(result: watcher.Report) -> None:
    """Prints what one reconcile found and proposed.

    Args:
        result: The reconcile's report.
    """
    print(
        f"{len(result.changes)} changes, {len(result.facts)} concepts"
        f" updated, {len(result.proposals)} proposals for review"
    )
    for proposal in result.proposals:
        print(f"review: {proposal}")


def sweep(
    keeper: watcher.Watcher,
    monitor: drift.Monitor | None,
    name: str | None,
    asset: str | None,
) -> watcher.Report:
    """Runs the reconciles one watch asks for.

    With an asset, only that asset is reconciled. Otherwise each asset
    a fresh drift line names is reconciled first, then the scheduled
    reconcile of one source or all of them runs. Drift lines are only
    hints: when they cannot be read, the reason is printed and the
    scheduled reconcile runs all the same.

    Args:
        keeper: The watcher.
        monitor: Reads the server's drift lines, or None to read
            none.
        name: The source to reconcile, or None for every source.
        asset: The only asset to reconcile, or None.

    Returns:
        One report for every reconcile that ran.

    Raises:
        groundwork.core.errors.Invalid: No source has the name.
    """
    if asset is not None:
        return keeper.trigger(asset)
    targets: tuple[str, ...] = ()
    if monitor is not None:
        try:
            targets = monitor.assets(
                watcher.load(keeper.state), keeper.clock()
            )
        except (errors.Denial, errors.Breach) as error:
            print(f"drift: lines not read: {error}")
    reports = []
    for target in targets:
        print(f"drift: reconciling {target}")
        reports.append(keeper.trigger(target))
    reports.append(keeper.reconcile(name))
    return watcher.combine(reports)


def watch(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Reconciles the bundle with one source, all of them, or an asset.

    With watch.remote set, as in the job, the bundle's repository is
    cloned into a working folder, the clone is reconciled, and its
    edits are pushed on a dated branch, never to main, for a person or
    CI to open a pull request from. There, when a deploy block names
    the service, the drift lines the server logged since the last
    reconcile are read first, and each asset they name is reconciled
    before the scheduled reconcile. Without watch.remote, the local
    bundle is reconciled and the edits stay there. With --asset, only
    that asset is reconciled, and no drift lines are read.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero.

    Raises:
        groundwork.core.errors.Invalid: Two different sources, or a
            source and an asset, are named.
        groundwork.core.errors.Error: A Git command failed.
    """
    name = arguments.target or arguments.source
    if arguments.target and arguments.source not in (None, arguments.target):
        raise errors.Invalid("name one source, not two")
    if name and arguments.asset:
        raise errors.Invalid("name a source or an asset, not both")
    settings = settle(arguments)
    found = gather(settings, parts)
    if not settings.watch.remote:
        keeper = wiring.reconciler(found, wiring.shelf(settings), clock(parts))
        tally(sweep(keeper, None, name, arguments.asset))
        print(
            f"the edits stay in {keeper.shelf.root}; set watch.remote to push"
            " them on a branch"
        )
        return 0
    publisher = wiring.publisher(settings, parts.git)
    monitor = None
    if arguments.asset is None:
        monitor = wiring.monitor(settings, parts.drift, parts.identity)
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder) / "bundle"
        publisher.run(
            ["git", "clone", "--quiet", "--", publisher.remote, str(root)]
        )
        keeper = wiring.reconciler(found, bundles.Bundle(root), clock(parts))
        result = sweep(keeper, monitor, name, arguments.asset)
        tally(result)
        pushed = publisher.publish(root, result, clock(parts)().date())
    if pushed is None:
        print("nothing to publish; no branch was pushed")
    else:
        print(
            f"pushed branch {pushed.branch} at {pushed.commit};"
            " open a pull request from it to main"
        )
    return 0


def filings(
    settings: config.Config, name: str, parts: wiring.Overrides
) -> wiring.Filings | None:
    """Gives the filed facts a collection's figures are checked with.

    Only the xbrl source documents.<name>.xbrl names is built.

    Args:
        settings: The configuration.
        name: The collection's name.
        parts: The overrides.

    Returns:
        The xbrl source's facts method, or None when the collection
        names no xbrl source.

    Raises:
        groundwork.core.errors.Invalid: The source cannot be built or
            reads no facts.
    """
    label = wiring.collection(settings, name).xbrl
    if label is None:
        return None
    found = parts.sources
    if found is None:
        chosen = [entry for entry in settings.sources if entry.name == label]
        narrowed = settings.model_copy(update={"sources": tuple(chosen)})
        found = wiring.sources(
            narrowed,
            parts.plugins,
            parts.connect,
            parts.identity,
            environment(parts),
        )
    return wiring.filings(found, label)


def collect(
    settings: config.Config,
    name: str,
    loaded: Mapping[str, pack.Pack],
    parts: wiring.Overrides,
) -> int:
    """Reads one collection's documents into the ledger.

    Without overrides, the documents are listed and read from Cloud
    Storage as the running identity, and page text comes from each
    PDF's text layer, or from OCR for scanned pages. The ledger is
    created first, if need be, and the packs' row access policies
    are applied to it.

    Args:
        settings: The configuration.
        name: The collection's name.
        loaded: The loaded packs.
        parts: The overrides.

    Returns:
        How many facts were held for review.

    Raises:
        groundwork.core.errors.Invalid: The collection, its kind, its
            extractor or a document cannot be read, or a policy grants
            a role the collection names no reader for.
    """
    entry = wiring.collection(settings, name)
    readings: Iterable[wiring.Reading]
    pages = None
    if parts.documents is not None:
        readings = parts.documents(name)
    else:
        library = wiring.Library(
            name,
            entry,
            parts.files or wiring.files(parts.identity),
            parts.ocr or wiring.recognizer(name, entry),
        )
        readings, pages = library.readings(), library.texts
    chosen = parts.extractor or wiring.extractor(
        settings,
        name,
        wiring.genre(name, loaded),
        parts.writer,
        pages,
        loaded.values(),
    )
    flow = wiring.pipeline(
        settings,
        name,
        loaded,
        chosen,
        parts.book,
        filings(settings, name, parts),
    )
    flow.ledger.create()
    held = 0
    for reading in readings:
        result = flow.run(
            reading.document,
            reading.texts,
            reading.entity,
            reading.basis,
            reading.currency,
        )
        held += len(result.held)
        print(
            f"{name}: {reading.document.uri}: {result.status},"
            f" {len(result.loaded)} loaded, {len(result.held)} held"
        )
    return held


def extract(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Reads each collection's documents into the ledger.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero when every fact was loaded, one when any was held.

    Raises:
        groundwork.core.errors.Invalid: A collection is unknown or
            cannot be read.
    """
    settings = settle(arguments)
    names = [arguments.collection] if arguments.collection else []
    names = names or sorted(settings.documents)
    loaded = wiring.packs(settings, parts.packs or wiring.PACKS)
    held = sum(collect(settings, name, loaded, parts) for name in names)
    return FAILED if held else 0


def serve(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Serves the bundle over MCP until the process is stopped.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero once the server stops.
    """
    settings = settle(arguments)
    environ = environment(parts)
    authority = parts.authority
    if authority is None and wiring.issuing(settings):
        authority = wiring.authority(settings, environ)
    found = wiring.executors(gather(settings, parts), parts.submit)
    kit = wiring.toolbox(
        settings,
        wiring.shelf(settings),
        found,
        issuer(settings, parts),
        clock(parts),
        parts.meter or wiring.meter(settings, environ),
    )
    guard = wiring.authenticator(settings, authority, parts.directory, environ)
    app = wiring.application(settings, kit, authority, guard)
    if parts.serve is not None:
        parts.serve(app)
    else:
        wiring.listen(app, environ)
    return 0


def contestants(
    settings: config.Config, chosen: plans.Plan, parts: wiring.Overrides
) -> dict[str, seams.Arm]:
    """Builds the plan's arms, unless the overrides supply them.

    Args:
        settings: The configuration.
        chosen: The evaluation plan.
        parts: The overrides.

    Returns:
        Each arm the plan names, in plan order.

    Raises:
        groundwork.core.errors.Invalid: An arm is not supplied or
            cannot be built.
    """
    if parts.arms is None:
        authority = parts.authority
        if authority is None and wiring.issuing(settings):
            authority = wiring.authority(settings, environment(parts))
        return wiring.arms(
            settings,
            chosen.arms,
            authority,
            subject=parts.subject,
            caller=parts.credentials,
        )
    missing = [name for name in chosen.arms if name not in parts.arms]
    if missing:
        raise errors.Invalid(f"no arm is wired for {missing}")
    return {name: parts.arms[name] for name in chosen.arms}


def probe(
    settings: config.Config,
    built: harnesses.Harness,
    pools: Mapping[str, Sequence[values.Question]],
    concepts: Sequence[values.Concept],
    defects: Sequence[seams.Mutation],
    parts: wiring.Overrides,
) -> sensitivity.Sensitivity | None:
    """Runs the mutation self-test, when evaluation.mutations asks.

    The test never calls the deployed server, which cannot see a
    mutation. It copies the bundle to a temporary folder and serves
    the copy itself, with the configured sources and credentials, on
    127.0.0.1, one server per principal the questions run as; the
    product arm's agent is pointed at them. Each mutation is published
    into the copy, its holdout questions are asked again, and the
    original concepts are published back, whatever happened. The
    servers stop and the copy is removed at the end.

    Args:
        settings: The configuration.
        built: The harness the trials ran in; its judges, runner and
            principals are reused.
        pools: The questions, by pool.
        concepts: The bundle's original concepts.
        defects: The mutations to apply.
        parts: The overrides.

    Returns:
        How many mutations the harness caught, or None when the
        self-test is off.

    Raises:
        groundwork.core.errors.Invalid: The product arm is unknown, no
            mutation is chosen, or the bundle cannot be copied.
        groundwork.core.errors.Error: A local server did not start.
    """
    if not settings.evaluation.mutations:
        return None
    if not defects:
        raise errors.Invalid(
            "evaluation.mutations is on, but neither the plan nor a pack"
            " names a mutation"
        )
    flat = [question for found in pools.values() for question in found]
    found = wiring.executors(gather(settings, parts), parts.submit)
    stage = selftest.Stage(
        settings, found, issuer(settings, parts), clock(parts)
    )
    with stage:
        local = selftest.harness(built, stage, parts.subject)
        measured = sensitivity.measure(
            local, flat, concepts, defects, stage.publish
        )
    print(
        f"the harness caught {measured.caught} of {measured.total}"
        " mutations"
    )
    return measured


def audit(
    settings: config.Config, pools: Mapping[str, Sequence[values.Question]]
) -> dict[str, report.Audit]:
    """Checks the dual gold of every family that uses it.

    Args:
        settings: The configuration; evaluation.audits names the file
            of the audits people recorded.
        pools: The questions, by pool.

    Returns:
        Each family with dual gold, by name: whether its metamorphic
        relations hold on the gold and whether its audit passed.

    Raises:
        groundwork.core.errors.Invalid: The audits file cannot be read
            or is malformed.
    """
    named = settings.evaluation.audits
    records = audits.load(pathlib.Path(named)) if named else {}
    flat = [question for found in pools.values() for question in found]
    return audits.audit(flat, records)


def announce(team: wiring.Crew, batch: generator.Batch) -> None:
    """Prints what the question agents' checks kept and refused.

    Nothing an agent wrote is dropped silently: every rejected
    paraphrase and every dropped dual question is printed with its
    reason.

    Args:
        team: The agents that ran.
        batch: The generated questions and the refusals.
    """
    if team.paraphraser is not None:
        kept = sum(paraphrase.TAG in q.tags for q in batch.questions)
        print(f"paraphrases: {kept} kept, {len(batch.rejected)} rejected")
        for rejection in batch.rejected:
            print(
                f"  rejected for {rejection.question}: {rejection.reason}:"
                f" {rejection.text!r}"
            )
    if team.synthesizer is not None:
        admitted = sum(q.gold.oracle == "dual" for q in batch.questions)
        print(f"dual: {admitted} admitted, {len(batch.disputes)} dropped")
        for dispute in batch.disputes:
            print(f"  dropped: {dispute.reason}: {dispute.text!r}")


def evaluate(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Runs the harness and writes the report and its evidence.

    The questions come from the plan's pools, people's verified
    questions among them, with the packs' adversaries; the judges are
    those the packs and questions name. The agent roles under models
    word synthetic questions: a paraphraser rewords them, and a
    synthesizer with two solvers words the dual families, each reply
    checked by code; what the checks refused is printed. The report
    carries the audits of every family whose gold is dual, so such
    gold gates only when its relations hold and a person's audit
    passed. With evaluation.mutations on, the harness then tests
    itself against a local server of its own. The report goes to
    runs/<timestamp>/ as report.md, report.json and evidence.json, the
    last for the gate, and the folder is copied under
    evaluation.archive when it is set.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero.

    Raises:
        groundwork.core.errors.Invalid: The plan, a pool, a pack's
            suite, an arm or the audits file is invalid.
    """
    settings = settle(arguments)
    chosen = plans.load(
        pathlib.Path(arguments.plan or settings.evaluation.plan)
    )
    shelf = wiring.shelf(settings)
    concepts = shelf.load()
    loaded = wiring.packs(settings, parts.packs or wiring.PACKS)
    picked = wiring.suite(loaded)
    team = wiring.crew(
        settings,
        wiring.writers(settings, loaded.values(), parts.models),
        lambda: gather(settings, parts),
        lambda: running(parts),
    )
    pools = wiring.questions(
        settings,
        chosen,
        concepts,
        picked.adversaries,
        team,
        lambda batch: announce(team, batch),
    )
    if arguments.split:
        split = values.Split(arguments.split)
        pools = {
            name: [entry for entry in found if entry.split == split]
            for name, found in pools.items()
        }
    named = [q.judge for found in pools.values() for q in found]
    environ = environment(parts)
    built = wiring.harness(
        chosen,
        contestants(settings, chosen, parts),
        wiring.principals(settings),
        environ,
        wiring.judges([*picked.judges, *named]),
    )
    seed = settings.evaluation.split.seed
    result = built.run(pools, chosen.runs, seed)
    result = dataclasses.replace(result, audits=audit(settings, pools))
    defects = wiring.mutations(chosen, picked)
    measured = probe(settings, built, pools, concepts, defects, parts)
    sha = parts.commit or wiring.commit(shelf.root, environ)
    kept = gate.Evidence(result, sha, wiring.digest(settings), measured)
    folder = RUNS / clock(parts)().strftime(STAMP)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.md").write_text(result.markdown(), encoding="utf-8")
    (folder / "report.json").write_text(result.json(), encoding="utf-8")
    (folder / evidence.NAME).write_text(evidence.dump(kept), encoding="utf-8")
    print(f"wrote {folder}")
    if settings.evaluation.archive:
        keeper = archive.Archive(parts.upload)
        for uri in keeper.store(folder, settings.evaluation.archive):
            print(f"archived {uri}")
    return 0


def evolve(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Explains a run's development failures and proposes fixes.

    With models.triage set, a model also explains each failure, for
    people only: its note is flagged when it disagrees with the
    deterministic class or cites a call the answer never made, and
    the class reported stays the deterministic one.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero.
    """
    settings = settle(arguments)
    kept = evidence.read(pathlib.Path(arguments.run))
    triage = None
    if settings.models.triage is not None:
        loaded = wiring.packs(settings, parts.packs or wiring.PACKS)
        writers = wiring.writers(settings, loaded.values(), parts.models)
        triage = wiring.triage(settings, writers)
    summary = lessons.summarize(kept.report.verdicts, wiring.explain, triage)
    print(summary.markdown(), end="")
    return 0


def deploy(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Runs the gate, then prints or runs the release commands.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero when the gate admitted the release and every command
        ran or was printed, one when the gate refused it.
    """
    settings = settle(arguments)
    config.deployable(settings)
    current = evidence.read(pathlib.Path(arguments.report))
    previous = None
    if arguments.previous:
        previous = evidence.read(pathlib.Path(arguments.previous))
    decision = gate.admit(current, previous, wiring.policy(settings))
    verdict = "admitted" if decision.admitted else "refused"
    print(f"the gate {verdict} commit {current.commit}:")
    for reason in decision.reasons:
        print(f"  - {reason}")
    if not decision.admitted:
        return FAILED
    target = wiring.release(
        settings, current.commit, wiring.digest(settings), previous is None
    )
    execute = parts.run or wiring.execute

    def show(argv: list[str]) -> int:
        """Prints one command, and runs it when asked to apply.

        Args:
            argv: The command.

        Returns:
            Its exit code, or zero when it is only printed.
        """
        print(shlex.join(argv))
        return execute(argv) if arguments.apply else 0

    wiring.deployer(show).ship(target, decision)
    return 0


def bridge(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Scores definitions against a corpus's held-out questions.

    Writes bridge.json and bridge.md to the output folder, with the
    bundles and database copies it built under work/ beside them.

    Args:
        arguments: The parsed command line.
        parts: The overrides; only the clock is used.

    Returns:
        Zero once the report is written.

    Raises:
        groundwork.core.errors.Invalid: The corpus is malformed or
            names no such database.
    """
    options = bridging.Options(
        arms=tuple(dict.fromkeys(arguments.arm or shelves.ARMS)),
        modes=tuple(dict.fromkeys(arguments.history or bridging.MODES)),
        databases=tuple(dict.fromkeys(arguments.database or ())),
        haystack=arguments.haystack,
        replay=arguments.replay,
        seed=arguments.seed,
        resamples=arguments.resamples,
        budgets=tuple(
            dict.fromkeys(arguments.budget or bridging.Options().budgets)
        ),
        schema=arguments.schema,
        decoys=arguments.decoys,
        scale=arguments.scale,
    )
    stamp = clock(parts)().strftime(STAMP)
    folder = pathlib.Path(arguments.out or RUNS / f"bridge-{stamp}")
    source = corpora.Corpus(pathlib.Path(arguments.corpus))
    result = bridging.run(source, options, folder / "work")
    saved, text = tables.write(result, folder)
    print(
        f"{len(result.overlaps)} sound questions, {len(result.noisy)}"
        f" noisy; wrote {saved} and {text}"
    )
    for row in tables.groups(result):
        if row["group"] == tables.ALL:
            recall = tables.dig(row, "recall", "5")
            arm, mode = row["arm"], row["mode"]
            print(f"  {arm} {mode}: recall@5 {recall}")
    return 0


def solve(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Has the agent model write SQL for a corpus's held-out questions.

    The model is models.agent, at models.temperature, under the
    configuration's egress rule. Every reply is kept under the cache
    folder, so a rerun asks the model only what it has not answered.
    A reply cap shapes a reply, so it is part of each reply's key
    when it is set; the deadline is not, since a reply that came in
    time is the same whatever the deadline was.
    Writes solve.json and solve.md to the output folder, with the
    bundles and renamed copies it built under work/ beside them.
    With --arm agent the same model also drives retrieval's steps as
    tools, each of its turns kept under the cache folder too, keyed
    on the whole conversation.
    With --repeat N, N of the prompts asked are drawn at random,
    asked of the model again past the cache, and the share of
    identical replies is reported.

    Args:
        arguments: The parsed command line.
        parts: The overrides; the clock, models for the writer and
            speaker for the agent arm's turns.

    Returns:
        Zero once the report is written.

    Raises:
        groundwork.core.errors.Invalid: The configuration or corpus
            is invalid, or names no such database.
    """
    settings = settle(arguments)
    chosen = settings.models.agent
    model = (
        parts.models(chosen)
        if parts.models is not None
        else wiring.compose(settings, chosen)
    )
    shaping: dict[str, object] = {
        "provider": chosen.provider,
        "temperature": settings.models.temperature,
        "thinking": chosen.thinking,
        "window": chosen.window,
    }
    if chosen.reply is not None:
        shaping["reply"] = chosen.reply
    writer = memo.Memo(model, pathlib.Path(arguments.cache), shaping)
    sample = determinism.Sample(writer, arguments.repeat, arguments.seed)
    options = solving.Options(
        arms=tuple(dict.fromkeys(arguments.arm or context.ARMS)),
        modes=tuple(dict.fromkeys(arguments.history or bridging.MODES)),
        databases=tuple(dict.fromkeys(arguments.database or ())),
        renamed=arguments.renamed,
        budget=arguments.budget,
        steps=arguments.steps,
        deadline=arguments.deadline,
        limit=arguments.limit,
        seed=arguments.seed,
        resamples=arguments.resamples,
        schema=arguments.schema,
        decoys=arguments.decoys,
        scale=arguments.scale,
    )
    stamp = clock(parts)().strftime(STAMP)
    folder = pathlib.Path(arguments.out or RUNS / f"solve-{stamp}")
    source = corpora.Corpus(pathlib.Path(arguments.corpus))
    done: list[solving.Trial] = []

    def tell(trial: solving.Trial) -> None:
        """Prints progress every EVERY trials.

        Args:
            trial: The trial just ruled on.
        """
        done.append(trial)
        if len(done) % EVERY == 0:
            print(
                f"  {len(done)} asked: {trial.database} {trial.arm}"
                f" {trial.mode} {trial.variant}; {writer.hits} from the"
                f" cache, {writer.misses} from the model",
                flush=True,
            )

    speak = None
    if agent.AGENT in options.arms:
        talker = parts.speaker or wiring.speaker(settings)
        speak = agent.Cached(talker, writer)
    work = folder / "work"
    result = solving.run(source, sample, options, work, tell, speak)
    if arguments.repeat:
        repeated = sample.repeat(model)
        result = dataclasses.replace(result, repeated=repeated)
    saved, text = accuracy.write(result, folder)
    print(
        f"{len(result.trials)} trials by {result.model}: {writer.hits}"
        f" replies from the cache, {writer.misses} from the model;"
        f" wrote {saved} and {text}"
    )
    silent = [trial for trial in result.trials if trial.unanswered()]
    if silent:
        print(
            f"  {len(silent)} unanswered, counted wrong; the same command"
            f" asks them again. First: {silent[0].detail}"
        )
    if result.repeated is not None:
        found = result.repeated
        steady = tables.number(found.fraction())
        print(
            f"  determinism: {found.identical} of {found.asked} replies"
            f" identical when asked again ({steady}); {found.failed} failed"
        )
    for row in accuracy.rows(result):
        if row["group"] == accuracy.ALL:
            variant, arm, mode = row["variant"], row["arm"], row["mode"]
            share = row["accuracy"]
            print(f"  {variant} {arm} {mode}: accuracy {share}")
    return 0


def smoke(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Asks a corpus database's held-out questions of the product.

    The database is built into a bundle and served by the real MCP
    server on 127.0.0.1; the configured agent answers each question
    through it. Writes smoke.json to the output folder.

    Args:
        arguments: The parsed command line.
        parts: The overrides; the clock, and subject for the agent.

    Returns:
        Zero when the agent called a tool for some question; one when
        it called none at all.

    Raises:
        groundwork.core.errors.Invalid: The configuration or corpus
            is invalid, or names no such database.
        groundwork.core.errors.Error: A local server did not start.
    """
    settings = settle(arguments)
    subject = parts.subject or wiring.agency(
        settings, timeout=arguments.timeout
    )
    stamp = clock(parts)().strftime(STAMP)
    folder = pathlib.Path(arguments.out or RUNS / f"smoke-{stamp}")
    source = corpora.Corpus(pathlib.Path(arguments.corpus))
    probes = smokes.run(
        source,
        arguments.database,
        settings,
        subject,
        folder / "work",
        (arguments.history, arguments.limit),
    )
    about = {
        "model": settings.models.agent.model,
        "database": arguments.database,
        "history": arguments.history,
    }
    saved = smokes.write(probes, folder, about)
    print(f"{smokes.sentence(probes)}; wrote {saved}")
    for line in smokes.lines(probes):
        print(line)
    return 0 if any(probe.tools for probe in probes) else FAILED


COMMANDS: Mapping[str, Command] = {
    "init": init,
    "preflight": preflight,
    "build": build,
    "verify": verify,
    "watch": watch,
    "extract": extract,
    "serve": serve,
    "evaluate": evaluate,
    "evolve": evolve,
    "deploy": deploy,
    "bridge": bridge,
    "solve": solve,
    "smoke": smoke,
}


def main(
    argv: Sequence[str] | None = None,
    overrides: wiring.Overrides | None = None,
) -> int:
    """Runs one command.

    Args:
        argv: The arguments after the program name; by default the
            process's own.
        overrides: Collaborators to use instead of the real ones.

    Returns:
        The exit code: 0 on success, 1 when a check failed, 2 for a
        usage or configuration error.
    """
    try:
        arguments = parser().parse_args(argv)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else USAGE
    try:
        return COMMANDS[arguments.command](
            arguments, overrides or wiring.Overrides()
        )
    except errors.Invalid as error:
        print(f"groundwork: {error}", file=sys.stderr)
        return USAGE
    except errors.Error as error:
        print(f"groundwork: {error}", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
