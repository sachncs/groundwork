# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Main: the groundwork command and its ten sub-commands.

Each command reads groundwork.yaml, asks the wiring for what it needs
and tells one part of the story: init writes the configuration,
preflight checks each source's access, build drafts concepts, verify
records a review, watch reconciles, extract reads statements, serve
answers over MCP, evaluate runs the harness, evolve explains the
failures and deploy ships what the gate admits.

Exit codes: 0 when the command succeeded, 1 when a check failed, and
2 for a usage or configuration error. A Groundwork error is printed
as one line, never as a traceback.

Typical use:

    >>> from groundwork.cli import main
    >>> main.parser().parse_args(["build", "--source", "ledger"]).source
    'ledger'
    >>> sorted(main.COMMANDS)[:3]
    ['build', 'deploy', 'evaluate']
"""

import argparse
import datetime
import os
import pathlib
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence

from groundwork.build import drafts
from groundwork.build import verify as reviews
from groundwork.cli import evidence
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation import plan as plans
from groundwork.evolve import report as lessons
from groundwork.release import gate
from groundwork.settings import config
from groundwork.settings import template

CONFIG = "groundwork.yaml"
RUNS = pathlib.Path("runs")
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
    return top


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
    identity = parts.identity if parts.identity is not None else wiring.adc()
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
    author = parts.writer or wiring.writer(settings)
    made = wiring.builder(
        settings, found, author, wiring.shelf(settings), clock(parts)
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


def watch(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Reconciles the bundle with one source or all of them.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero.

    Raises:
        groundwork.core.errors.Invalid: Two different sources are
            named.
    """
    name = arguments.target or arguments.source
    if arguments.target and arguments.source not in (None, arguments.target):
        raise errors.Invalid("name one source, not two")
    settings = settle(arguments)
    found = gather(settings, parts)
    keeper = wiring.reconciler(found, wiring.shelf(settings), clock(parts))
    result = keeper.reconcile(name)
    print(
        f"{len(result.changes)} changes, {len(result.facts)} concepts"
        f" updated, {len(result.proposals)} proposals for review"
    )
    for proposal in result.proposals:
        print(f"review: {proposal}")
    return 0


def extract(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Reads each collection's documents into the ledger.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero when every fact was loaded, one when any was held.

    Raises:
        groundwork.core.errors.Invalid: The collection is unknown, or
            no document reader is wired.
    """
    settings = settle(arguments)
    names = [arguments.collection] if arguments.collection else []
    names = names or sorted(settings.documents)
    loaded = wiring.packs(settings, parts.packs or wiring.PACKS)
    if parts.documents is None:
        raise errors.Invalid(
            "extract needs a reader of document page text; none is wired"
        )
    held = 0
    for name in names:
        flow = wiring.pipeline(
            settings, name, loaded, parts.extractor, parts.book
        )
        for reading in parts.documents(name):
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
    found = wiring.executors(gather(settings, parts), parts.submit)
    kit = wiring.toolbox(
        settings,
        wiring.shelf(settings),
        found,
        issuer(settings, parts),
        clock(parts),
    )
    authority = parts.authority or wiring.authority(settings, environ)
    app = wiring.application(settings, kit, authority)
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
        authority = parts.authority or wiring.authority(
            settings, environment(parts)
        )
        return wiring.arms(
            settings, chosen.arms, authority, caller=parts.credentials
        )
    missing = [name for name in chosen.arms if name not in parts.arms]
    if missing:
        raise errors.Invalid(f"no arm is wired for {missing}")
    return {name: parts.arms[name] for name in chosen.arms}


def evaluate(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Runs the harness and writes the report and its evidence.

    The report goes to runs/<timestamp>/ as report.md, report.json
    and evidence.json, the last for the gate.

    Args:
        arguments: The parsed command line.
        parts: The overrides.

    Returns:
        Zero.
    """
    settings = settle(arguments)
    chosen = plans.load(
        pathlib.Path(arguments.plan or settings.evaluation.plan)
    )
    shelf = wiring.shelf(settings)
    pools = wiring.questions(settings, chosen, shelf.load())
    if "gold" in chosen.pools:
        print("note: the gold pool has no reader yet and was left out")
    if arguments.split:
        split = values.Split(arguments.split)
        pools = {
            name: [entry for entry in found if entry.split == split]
            for name, found in pools.items()
        }
    environ = environment(parts)
    built = wiring.harness(
        chosen,
        contestants(settings, chosen, parts),
        wiring.principals(settings),
        environ,
    )
    result = built.run(pools, chosen.runs, settings.evaluation.split.seed)
    sha = parts.commit or wiring.commit(shelf.root, environ)
    kept = gate.Evidence(result, sha, wiring.digest(settings))
    folder = RUNS / clock(parts)().strftime(STAMP)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.md").write_text(result.markdown(), encoding="utf-8")
    (folder / "report.json").write_text(result.json(), encoding="utf-8")
    (folder / evidence.NAME).write_text(evidence.dump(kept), encoding="utf-8")
    print(f"wrote {folder}")
    return 0


def evolve(arguments: argparse.Namespace, parts: wiring.Overrides) -> int:
    """Explains a run's development failures and proposes fixes.

    Args:
        arguments: The parsed command line.
        parts: The overrides; unused.

    Returns:
        Zero.
    """
    del parts
    kept = evidence.read(pathlib.Path(arguments.run))
    summary = lessons.summarize(kept.report.verdicts, wiring.explain)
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
