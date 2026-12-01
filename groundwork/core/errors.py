# Copyright 2026 The Groundwork Authors. All rights reserved.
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
    """A source changed so that the bundle no longer matches it."""


class Invalid(Error):
    """Input failed validation: configuration, OKF or a pack rule."""
