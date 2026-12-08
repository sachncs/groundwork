# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Access: which concepts exist for a caller.

A concept bound to an asset is visible when the asset's source,
asked with the caller's own credentials, says the caller may read
it. Each answer is reused for a while per caller and asset, so a
search does not ask the platform again for every hit. Any concept
whose x-groundwork-visibility lists groups is also hidden from a
caller in none of them; a concept without that list and without a
binding is visible to everyone.

Every failure hides: an unknown source, credentials that cannot be
issued, or a source that cannot answer all leave the concept hidden.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.server import access
    >>> gate = access.Access({}, None)
    >>> term = values.Concept(path="glossary/pat", kind="Reference",
    ...                       extensions={"x-groundwork-visibility":
    ...                                   ["finance"]})
    >>> gate.visible(values.Principal(name="ada"), term)
    False
    >>> gate.visible(values.Principal(name="ada", groups=("finance",)),
    ...              term)
    True
"""

import time
from collections.abc import Callable, Mapping

from groundwork.core import errors
from groundwork.core import seams
from groundwork.core import values

VISIBILITY = "x-groundwork-visibility"
CACHE = 300.0
CAPACITY = 10000


def audience(concept: values.Concept) -> tuple[str, ...] | None:
    """Reads the groups a concept's visibility list admits.

    Args:
        concept: The concept.

    Returns:
        The listed groups, or None when the concept has no list. An
        empty list, null or empty string counts as no list.
    """
    listed = concept.extensions.get(VISIBILITY)
    if isinstance(listed, str):
        listed = [listed]
    if not isinstance(listed, list):
        return None
    groups = tuple(str(group) for group in listed if group)
    return groups or None


class Access:
    """Decides, and briefly remembers, what each caller may see.

    Attributes:
        sources: Each configured source, by name.
        credentials: Issues a caller's Google credentials.
        cache: Seconds a decision is reused.
        clock: Reads a monotonic time in seconds.
        decisions: Each remembered decision, keyed by caller, source
            and asset, with the time it was made.
    """

    def __init__(
        self,
        sources: Mapping[str, seams.Source],
        credentials: seams.Credentials | None,
        cache: float = CACHE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Creates the access model.

        Args:
            sources: Each configured source, by name.
            credentials: Issues a caller's Google credentials; None
                hides every bound concept.
            cache: Seconds a decision is reused; zero disables reuse.
            clock: Reads a monotonic time in seconds.
        """
        self.sources = dict(sources)
        self.credentials = credentials
        self.cache = cache
        self.clock = clock
        self.decisions: dict[tuple[str, str, str], tuple[float, bool]] = {}

    def visible(
        self, principal: values.Principal, concept: values.Concept
    ) -> bool:
        """Reports whether a concept exists for a caller.

        Args:
            principal: The caller.
            concept: The concept.

        Returns:
            True when the caller may see the concept.
        """
        return self.view(principal)(concept)

    def view(
        self, principal: values.Principal
    ) -> Callable[[values.Concept], bool]:
        """Builds the visibility test for one caller and one call.

        Credentials are issued at most once per view, and only when a
        decision is not remembered.

        Args:
            principal: The caller.

        Returns:
            A function that reports whether the caller may see a
            concept.
        """
        issued: list[object] = []

        def issue() -> object:
            """Issues the caller's credentials once for this view.

            Returns:
                The caller's credentials.

            Raises:
                groundwork.core.errors.Denial: No credentials can be
                    issued for the caller.
            """
            if not issued:
                if self.credentials is None:
                    raise errors.Denial("no credentials are configured")
                issued.append(self.credentials.issue(principal))
            return issued[0]

        def visible(concept: values.Concept) -> bool:
            """Reports whether the caller may see a concept.

            Args:
                concept: The concept.

            Returns:
                True when the caller may see it.
            """
            groups = audience(concept)
            if groups is not None and not set(groups) & set(principal.groups):
                return False
            if concept.binding is None:
                return True
            return self.decide(principal, concept.binding, issue)

        return visible

    def decide(
        self,
        principal: values.Principal,
        binding: values.Binding,
        issue: Callable[[], object],
    ) -> bool:
        """Asks a source whether the caller may read a bound asset.

        A decision is remembered for cache seconds. A failure is
        never remembered, so a caller who gains a grant is not kept
        out by an old error.

        Args:
            principal: The caller.
            binding: The concept's binding.
            issue: Issues the caller's credentials.

        Returns:
            True when the source grants read access.
        """
        key = (principal.name, binding.source, binding.name)
        now = self.clock()
        known = self.decisions.get(key)
        if known is not None and now - known[0] < self.cache:
            return known[1]
        source = self.sources.get(binding.source)
        if source is None:
            return False
        asset = values.Asset(
            source=binding.source, name=binding.name, kind=binding.kind
        )
        try:
            granted = bool(source.authorize(asset, issue()))
        except errors.Error:
            return False
        self.remember(key, now, granted)
        return granted

    def remember(
        self, key: tuple[str, str, str], now: float, granted: bool
    ) -> None:
        """Keeps a decision, dropping expired ones when the cache fills.

        Args:
            key: The caller, source and asset.
            now: When the decision was made.
            granted: The decision.
        """
        if self.cache <= 0:
            return
        if len(self.decisions) >= CAPACITY:
            self.decisions = {
                kept: entry
                for kept, entry in self.decisions.items()
                if now - entry[0] < self.cache
            }
            if len(self.decisions) >= CAPACITY:
                self.decisions.clear()
        self.decisions[key] = (now, granted)
