# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Journal: the one structured line the server logs, on drift.

When a data call finds that a source no longer holds what the bundle
describes, the server writes one JSON line naming the event, the
source, the asset, the concept and the moment. Cloud Run ships each
JSON line a service prints on stdout to Cloud Logging as a
jsonPayload, where the watch job finds it with the filter
jsonPayload.event="drift" and reconciles the asset it names.

The line never holds the caller's identity or the statement: only
where the drift was seen. The logger is injected; by default it is
Python's logging, printing each line alone on stdout.

Typical use:

    >>> import datetime
    >>> import logging
    >>> from groundwork.core import errors
    >>> from groundwork.server import journal
    >>> lines = []
    >>> class Keep(logging.Handler):
    ...     def emit(self, record):
    ...         lines.append(record.getMessage())
    >>> logger = logging.getLogger("doctest.journal")
    >>> logger.addHandler(Keep())
    >>> logger.propagate = False
    >>> moment = datetime.datetime(2026, 12, 1,
    ...                            tzinfo=datetime.timezone.utc)
    >>> journal.Journal(logger, lambda: moment).drift(
    ...     errors.Drift("gone", "warehouse", "acme.sales.orders"))
    >>> lines[0]  # doctest: +NORMALIZE_WHITESPACE
    '{"event": "drift", "source": "warehouse", "asset":
      "acme.sales.orders", "concept": null,
      "at": "2026-12-01T00:00:00+00:00"}'
"""

import datetime
import json
import logging
import sys
from collections.abc import Callable

from groundwork.core import errors

EVENT = "drift"
NAME = "groundwork.journal"


def console() -> logging.Logger:
    """Gives the logger that prints each line alone on stdout.

    The handler is added once, however often this is asked, and the
    logger does not pass lines on to the root logger.

    Returns:
        The logger.
    """
    logger = logging.getLogger(NAME)
    if not logger.handlers:
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(stream)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def now() -> datetime.datetime:
    """Reads the current moment in UTC.

    Returns:
        The moment, timezone-aware.
    """
    return datetime.datetime.now(datetime.timezone.utc)


class Journal:
    """Writes the server's drift signal as one JSON line.

    Attributes:
        logger: Where each line goes.
        clock: Reads the current moment, timezone-aware.
    """

    def __init__(
        self,
        logger: logging.Logger | None = None,
        clock: Callable[[], datetime.datetime] = now,
    ) -> None:
        """Creates the journal.

        Args:
            logger: Where each line goes; by default console().
            clock: Reads the current moment, timezone-aware.
        """
        self.logger = logger or console()
        self.clock = clock

    def drift(self, error: errors.Drift) -> None:
        """Logs one drift line at warning level.

        The line holds exactly the event, the source, the asset, the
        concept and the moment; the error's message, which may quote
        the caller's statement, is never written.

        Args:
            error: The drift a data call raised.
        """
        line = {
            "event": EVENT,
            "source": error.source,
            "asset": error.asset,
            "concept": error.concept,
            "at": self.clock().isoformat(),
        }
        self.logger.warning(json.dumps(line))
