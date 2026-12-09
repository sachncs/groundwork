# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The seams: the only interfaces in Groundwork.

A seam exists only where two or more implementations are planned.
Each is a structural Protocol, so implementations never inherit from
it. Every implementation must pass the seam's conformance suite in
tests/conformance, which states the contract as executable tests.

Implementations live in the module named by their one-word name and
hold the class of the same word, for example sources/bigquery.py
holds Bigquery, which satisfies Source.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Protocol, runtime_checkable

from groundwork.core import values

# Protocol stubs state the contract in their docstrings, so the Returns
# sections describe behaviour the stub body cannot show.
# pylint: disable=redundant-returns-doc


@runtime_checkable
class Source(Protocol):
    """A system data lives in, surveyed and queried in place.

    Contract:
        survey reads metadata only and is deterministic for an
        unchanged source. fingerprint is stable across runs. query
        runs read-only with the caller's credentials and refuses any
        statement that would write. authorize answers with the
        caller's credentials, never the server's.

    Attributes:
        name: The configured source name.
    """

    name: str

    def survey(self) -> Sequence[values.Asset]:
        """Reads the metadata of every asset the source holds.

        Returns:
            The assets, in a stable order.
        """
        ...

    def fingerprint(self, asset: values.Asset) -> values.Fingerprint:
        """Computes the fingerprint that reveals how an asset changed.

        Args:
            asset: An asset returned by survey.

        Returns:
            The asset's fingerprint.
        """
        ...

    def profile(
        self, asset: values.Asset, claims: Sequence[values.Claim]
    ) -> values.Profile:
        """Re-checks only the data facts the bundle asserts.

        Args:
            asset: The asset to profile.
            claims: The claims to re-check.

        Returns:
            The profile, listing the claims that no longer hold.
        """
        ...

    def authorize(self, asset: values.Asset, credentials: object) -> bool:
        """Reports whether the caller may read the asset.

        Args:
            asset: The asset in question.
            credentials: The caller's Google credentials.

        Returns:
            True when the platform grants the caller read access.
        """
        ...

    def query(
        self, statement: str, credentials: object, limits: values.Limits
    ) -> values.Receipt:
        """Runs a read-only statement with the caller's credentials.

        Args:
            statement: SQL, a log filter or an object path.
            credentials: The caller's Google credentials.
            limits: The caps the call must obey.

        Returns:
            The receipt of the executed call.

        Raises:
            groundwork.core.errors.Breach: The statement would write
                or exceed a limit.
            groundwork.core.errors.Denial: The platform denied access.
        """
        ...


@runtime_checkable
class Sketcher(Protocol):
    """A source that can summarize the values its columns hold.

    It is a second seam beside Source, so a source opts in to it by
    having a sketch method; one that cannot summarize its values
    cheaply, such as a log, does not.

    Contract:
        sketch reads values only and is deterministic for an
        unchanged asset. It sketches each column of a table at most
        once, by name, and never a sensitive column or a restricted
        asset.
    """

    def sketch(self, asset: values.Asset) -> Sequence[values.Sketch]:
        """Summarizes the values of each column of a table.

        Args:
            asset: An asset returned by survey.

        Returns:
            One sketch per column it summarizes, in column order.
        """
        ...


@runtime_checkable
class Sampler(Protocol):
    """A source that can read a sample of its text columns' values.

    It is a seam beside Source, as Sketcher is, so a source opts in
    to it by having a samples method; one that holds no columns, such
    as a log, does not.

    Contract:
        samples reads values only and is deterministic for an
        unchanged asset. It never reads a sensitive column or a
        restricted asset. For each text column (see texts.textual) it
        gives at most limit distinct non-null values, each at most
        texts.LONGEST characters long, sorted.
    """

    def samples(
        self, asset: values.Asset, limit: int
    ) -> Mapping[str, Sequence[str]]:
        """Reads the distinct short values of each text column.

        Args:
            asset: An asset returned by survey.
            limit: The most distinct values read per column.

        Returns:
            The sorted values of each column sampled, by its name.
        """
        ...


@runtime_checkable
class Writer(Protocol):
    """A language model that writes text for build, evolve and agents.

    Contract:
        write returns text only; it never executes anything. When a
        schema is given the text is JSON that matches it.

    Attributes:
        name: The model identifier, such as "gemini-x".
    """

    name: str

    def write(
        self, prompt: str, schema: Mapping[str, object] | None = None
    ) -> str:
        """Writes a response to a prompt.

        Args:
            prompt: The full prompt.
            schema: A JSON schema the response must match, if any.

        Returns:
            The response text.
        """
        ...


@runtime_checkable
class Extractor(Protocol):
    """Reads printed figures from document pages.

    Contract:
        Every figure carries its page and the value exactly as
        printed, so provenance can be checked against the page.

    Attributes:
        name: The extractor's name.
    """

    name: str

    def extract(
        self,
        document: values.Document,
        pages: Sequence[int],
        schema: Mapping[str, object],
    ) -> Sequence[values.Figure]:
        """Extracts the figures a pack's schema asks for.

        Args:
            document: The source document.
            pages: The located pages to read, starting at one.
            schema: The pack's extraction schema.

        Returns:
            The figures found, in page order.
        """
        ...


@runtime_checkable
class Judge(Protocol):
    """A deterministic scorer of one trial.

    Contract:
        rule is a pure function of the trial and the answer: the same
        input always gives the same verdict. No model is consulted.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name: str

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer met the trial's expectation.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict.
        """
        ...


@runtime_checkable
class Arm(Protocol):
    """One variant of the system compared in an evaluation.

    Contract:
        Arms in one evaluation use the same agent model and the same
        tool contract; they differ only in the meaning layer.

    Attributes:
        name: The arm's name.
    """

    name: str

    def answer(
        self, question: values.Question, principal: values.Principal
    ) -> values.Answer:
        """Answers a question on behalf of a principal.

        Args:
            question: The question to answer.
            principal: The identity the question runs as.

        Returns:
            The answer, with every receipt and concept consulted.
        """
        ...


@runtime_checkable
class Runner(Protocol):
    """Where trials execute.

    Contract:
        Every trial runs in isolation: no session, cache or state is
        shared between trials. The same shard gives the same results.

    Attributes:
        name: The runner's name.
    """

    name: str

    def run(
        self,
        trials: Sequence[values.Trial],
        act: Callable[[values.Trial], values.Verdict],
    ) -> Sequence[values.Verdict]:
        """Runs the trials this runner is responsible for.

        Args:
            trials: All trials of the evaluation.
            act: Runs one trial and returns its verdict.

        Returns:
            The verdicts of the trials this runner ran.
        """
        ...


@runtime_checkable
class Credentials(Protocol):
    """Issues the Google credentials a data call runs with.

    Contract:
        Never issues credentials with a write scope. Issues per
        request and never hands one principal's credentials to
        another.

    Attributes:
        name: The mode's name: "service", "group" or "user".
    """

    name: str

    def issue(self, principal: values.Principal) -> object:
        """Issues credentials for one principal.

        Args:
            principal: The caller.

        Returns:
            Google credentials scoped read-only for the caller.

        Raises:
            groundwork.core.errors.Denial: The principal has no grant.
        """
        ...


@runtime_checkable
class Mutation(Protocol):
    """A deliberate defect that tests whether evaluation notices.

    Contract:
        mutate returns a new list and leaves its input unchanged, so
        a mutation is reversible. The result stays valid OKF.

    Attributes:
        name: The mutation's name.
    """

    name: str

    def mutate(
        self, concepts: Sequence[values.Concept]
    ) -> Sequence[values.Concept]:
        """Applies the defect to a copy of the concepts.

        Args:
            concepts: The bundle's concepts.

        Returns:
            The mutated concepts.
        """
        ...


@runtime_checkable
class Adversary(Protocol):
    """An attacker that writes questions with known outcomes.

    Contract:
        Every question it writes carries the expected outcome known
        by construction.

    Attributes:
        name: The adversary's name.
    """

    name: str

    def attack(
        self, concepts: Sequence[values.Concept], count: int, seed: int
    ) -> Sequence[values.Question]:
        """Writes attack questions against a bundle.

        Args:
            concepts: The concepts visible in the target deployment.
            count: How many questions to write.
            seed: The seed for any randomness.

        Returns:
            The questions, each with its expected outcome.
        """
        ...
