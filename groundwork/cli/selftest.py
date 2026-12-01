# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Selftest: the mutation self-test, against a server of its own.

The product arm normally calls a deployed server, and a deployed
server never sees a mutation. So the self-test serves the mutations
itself. A Stage copies the bundle into a temporary folder and builds
search, access and tools over the copy with the configured sources
and credentials. For each principal the questions run as, a Listener
serves the MCP app on 127.0.0.1, on a free port, in a background
thread, naming every caller with the development authenticator: it
is enabled here and nowhere else, and only this process can reach the
port. The Product arm points the subject agent at those servers.

Publishing writes the concepts into the copy and rebuilds the tools
the request handlers read, so the next call sees the mutation; the
self-test publishes the originals back after each one. Leaving the
stage stops every server and removes the copy. The deployed endpoint
is never called.

Typical use:

    >>> import httpx
    >>> from starlette import applications, responses, routing
    >>> from groundwork.cli import selftest
    >>> def site(url):
    ...     async def hello(request):
    ...         return responses.PlainTextResponse(url)
    ...     return applications.Starlette(routes=[routing.Route("/", hello)])
    >>> listener = selftest.Listener(site)
    >>> listener.start()
    >>> httpx.get(listener.url).text == listener.url
    True
    >>> listener.stop()
    >>> listener.thread.is_alive()
    False
"""

import importlib
import pathlib
import secrets
import shutil
import socket
import tempfile
import threading
import time
import types
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from groundwork.bundle import bundle as bundles
from groundwork.cli import wiring
from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values
from groundwork.evaluation import harness as harnesses
from groundwork.evaluation import sensitivity
from groundwork.evaluation.arms import adk
from groundwork.evaluation.arms import agent
from groundwork.evaluation.arms import full
from groundwork.server import identity
from groundwork.server import oauth
from groundwork.server import server
from groundwork.server import tools
from groundwork.settings import config

HOST = "127.0.0.1"
WAIT = 10.0
PAUSE = 0.01
TOKEN = "development"
NAME = "groundwork-selftest"


def uvicorn() -> Any:
    """Loads the web server the self-test runs its servers with.

    Returns:
        The uvicorn module, which the mcp package installs.

    Raises:
        groundwork.core.errors.Invalid: uvicorn is not installed.
    """
    try:
        return importlib.import_module("uvicorn")
    except ImportError as error:
        raise errors.Invalid(
            "the mutation self-test needs uvicorn, which the mcp package"
            " installs"
        ) from error


def token(principal: values.Principal) -> str:
    """Gives the bearer token the product arm sends to a local server.

    The development authenticator reads no token, so it is a fixed
    word that grants nothing anywhere else.

    Args:
        principal: The principal; unused.

    Returns:
        The fixed token.
    """
    del principal  # Unused: each local server names one caller.
    return TOKEN


class Listener:
    """One web application served on a free local port, in a thread.

    Attributes:
        socket: The listening socket, bound to a free port on
            127.0.0.1 before the application is built.
        url: The base URL, http://127.0.0.1:<port>.
        server: The uvicorn server.
        thread: The background thread it runs in.
    """

    def __init__(self, build: Callable[[str], Any]) -> None:
        """Binds a free port and builds the application for it.

        Args:
            build: Builds the ASGI application from the base URL it
                is served at.

        Raises:
            groundwork.core.errors.Invalid: uvicorn is not installed.
        """
        library = uvicorn()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind((HOST, 0))
        self.url = f"http://{HOST}:{self.socket.getsockname()[1]}"
        settings = library.Config(
            build(self.url), log_level="warning", lifespan="on"
        )
        self.server = library.Server(settings)
        self.thread = threading.Thread(target=self.run, name=NAME, daemon=True)

    def run(self) -> None:
        """Serves on the bound socket until asked to stop.

        uvicorn exits when its startup fails; here that only ends the
        thread, and start reports it.
        """
        try:
            self.server.run(sockets=[self.socket])
        except SystemExit:
            return

    def start(self) -> None:
        """Starts serving and waits until the server accepts calls.

        Side effects: starts the background thread.

        Raises:
            groundwork.core.errors.Error: The server did not start
                within ten seconds; it is stopped.
        """
        self.thread.start()
        deadline = time.monotonic() + WAIT
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                self.stop()
                raise errors.Error(
                    f"no self-test server started at {self.url}"
                )
            time.sleep(PAUSE)

    def stop(self) -> None:
        """Stops serving and waits for the thread to end.

        Side effects: asks the server to exit, joins its thread for
        up to ten seconds and closes the socket.
        """
        self.server.should_exit = True
        if self.thread.is_alive():
            self.thread.join(WAIT)
        self.socket.close()


class Stage:
    """A temporary copy of the bundle, served to the product arm.

    Use it as a context manager: entering copies the bundle and
    builds the tools, leaving stops every server and removes the copy.

    Attributes:
        settings: The configuration.
        sources: The configured sources, by name, BigQuery ones as
            Executors.
        issuer: Issues callers' credentials for data calls.
        clock: Reads the current moment, for freshness.
        folder: The temporary folder holding the copy, once entered.
        root: The copy's folder, once entered.
        kit: The tools every local server's handlers read now.
        listeners: The running servers, by the principal they name.
        lock: Serializes starting servers.
    """

    def __init__(
        self,
        settings: config.Config,
        sources: Mapping[str, seams.Source],
        issuer: seams.Credentials | None,
        clock: Callable[[], Any] = wiring.now,
    ) -> None:
        """Prepares the stage; nothing is copied or served yet.

        Args:
            settings: The configuration; bundle.path is copied.
            sources: The configured sources, by name.
            issuer: Issues callers' credentials for data calls.
            clock: Reads the current moment, for freshness.
        """
        self.settings = settings
        self.sources = dict(sources)
        self.issuer = issuer
        self.clock = clock
        self.folder: pathlib.Path | None = None
        self.root = pathlib.Path()
        self.kit: tools.Tools | None = None
        self.listeners: dict[values.Principal, Listener] = {}
        self.lock = threading.Lock()

    def __enter__(self) -> "Stage":
        """Copies the bundle and builds the tools over the copy.

        Returns:
            The stage.

        Raises:
            groundwork.core.errors.Invalid: The bundle cannot be
                copied.
        """
        self.folder = pathlib.Path(tempfile.mkdtemp(prefix="groundwork-"))
        self.root = self.folder / "bundle"
        try:
            shutil.copytree(
                self.settings.bundle.path,
                self.root,
                ignore=shutil.ignore_patterns(".git"),
            )
        except OSError as error:
            self.remove()
            raise errors.Invalid(f"cannot copy the bundle: {error}") from error
        self.rebuild()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: types.TracebackType | None,
    ) -> None:
        """Stops every server and removes the copy.

        Args:
            kind: The exception's type, if one is leaving the block.
            error: The exception, if any.
            trace: Its traceback, if any.
        """
        del kind, error, trace  # Cleanup is the same either way.
        self.stop()
        self.remove()

    def remove(self) -> None:
        """Removes the temporary folder the stage made, if any.

        Side effects: deletes the copy; nothing else is touched.
        """
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder = None

    def rebuild(self) -> None:
        """Rebuilds search, access and tools over the copy.

        Side effects: replaces the tools the handlers read, so the
        next call sees the copy as it is now.
        """
        self.kit = wiring.toolbox(
            self.settings,
            bundles.Bundle(self.root),
            self.sources,
            self.issuer,
            self.clock,
        )

    def current(self) -> tools.Tools:
        """Gives the tools the local servers answer with now.

        Returns:
            The tools.

        Raises:
            groundwork.core.errors.Error: The stage was not entered.
        """
        if self.kit is None:
            raise errors.Error("the self-test stage was not entered")
        return self.kit

    def publish(self, concepts: Sequence[values.Concept]) -> None:
        """Makes the copy hold exactly the given concepts.

        Side effects: removes the concept files the concepts leave
        out, writes the concepts, regenerates the indexes and rebuilds
        the tools.

        Args:
            concepts: The concepts to serve, original or mutated.

        Raises:
            groundwork.core.errors.Invalid: A concept's path is not a
                valid concept ID.
        """
        shelf = bundles.Bundle(self.root)
        kept = {concept.path for concept in concepts}
        for stale in shelf.load():
            if stale.path not in kept:
                shelf.file(stale.path).unlink(missing_ok=True)
        shelf.publish(concepts)
        self.rebuild()

    def serve(self, url: str, principal: values.Principal) -> Any:
        """Builds the MCP app one local server runs.

        Args:
            url: The base URL it is served at.
            principal: The caller its development authenticator names.

        Returns:
            The ASGI application, reading the stage's current tools.
        """
        authority = oauth.Authority(
            oauth.Config(url=url, secret=secrets.token_hex(32), client=""),
            None,
            None,
            time.time,
        )
        gate = identity.Development(principal, enabled=True)
        app = server.build(
            self.current, authority, server.TRANSPORT, authenticator=gate
        )
        return server.web(app, authority, gate)

    def endpoint(self, principal: values.Principal) -> str:
        """Finds the local MCP endpoint that answers as a principal.

        Side effects: starts that principal's server the first time.

        Args:
            principal: The caller.

        Returns:
            The endpoint URL, on 127.0.0.1.

        Raises:
            groundwork.core.errors.Error: The server did not start.
        """
        with self.lock:
            found = self.listeners.get(principal)
            if found is None:
                found = Listener(lambda url: self.serve(url, principal))
                found.start()
                self.listeners[principal] = found
        return found.url + oauth.ENDPOINT

    def stop(self) -> None:
        """Stops every local server.

        Side effects: joins each server's thread.
        """
        with self.lock:
            for listener in self.listeners.values():
                listener.stop()
            self.listeners.clear()


class Product:
    """The full arm, pointed at the stage's local servers.

    Attributes:
        name: The arm's name, the product's.
        agent: The subject agent.
        stage: Gives the local endpoint for each principal.
    """

    name = sensitivity.PRODUCT

    def __init__(self, subject: agent.Agent, stage: Stage) -> None:
        """Creates the arm.

        Args:
            subject: The subject agent.
            stage: Gives the local endpoint for each principal.
        """
        self.agent = subject
        self.stage = stage

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Answers a question through the principal's local server.

        Args:
            question: The question.
            principal: The identity the question runs as.

        Returns:
            The answer, with every receipt and concept consulted.

        Raises:
            groundwork.core.errors.Error: The server did not start or
                the conversation failed.
        """
        address = self.stage.endpoint(principal)
        return full.Full(self.agent, address, token).answer(
            question, principal
        )


def harness(
    built: harnesses.Harness,
    stage: Stage,
    subject: agent.Agent | None = None,
) -> harnesses.Harness:
    """Builds the harness the self-test asks its questions in.

    Args:
        built: The evaluation's harness; its judges, runner and
            principals are reused.
        stage: The stage the product arm is pointed at.
        subject: The agent; by default ADK on models.agent.

    Returns:
        A harness whose only arm is the product, on the stage.
    """
    chosen = subject or adk.default(stage.settings.models.agent.model)
    arms = {sensitivity.PRODUCT: Product(chosen, stage)}
    return harnesses.Harness(
        arms, built.judges, built.runner, built.principals
    )
