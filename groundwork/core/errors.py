# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The ways the Groundwork story can go wrong.

Every exception Groundwork raises derives from Error, so callers can
catch the whole family at a boundary. Each subclass names one kind of
failure in one word.
"""


class Error(Exception):
    """The root of every Groundwork exception."""


class Denial(Error):
    """The data platform or the access model refused the caller."""


class Refusal(Error):
    """The system declined to answer because it cannot ground one."""


class Breach(Error):
    """A statement would write data or exceed a limit."""


class Drift(Error):
    """A source changed so that the bundle no longer matches it.

    A source raises it with the platform's message alone. The server's
    tools raise it again naming where the drift was seen, so that the
    server can log the signal the watch job reads.

    Attributes:
        source: The source the drift was seen on, or None.
        asset: The asset that no longer matches, or None.
        concept: The concept that may be stale, or None.
    """

    def __init__(
        self,
        message: str,
        source: str | None = None,
        asset: str | None = None,
        concept: str | None = None,
    ) -> None:
        """Records the message and where the drift was seen.

        Args:
            message: What went wrong, for the caller.
            source: The source the drift was seen on, if known.
            asset: The asset that no longer matches, if known.
            concept: The concept that may be stale, if known.
        """
        super().__init__(message)
        self.source = source
        self.asset = asset
        self.concept = concept


class Invalid(Error):
    """Input failed validation: configuration, OKF or a pack rule."""
