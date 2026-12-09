# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Budget: the bytes each caller may bill BigQuery in one day.

limits.bytes caps one query, but nothing in it stops a caller from
running many. A Budget holds each caller to limits.budget bytes a
UTC day, across every BigQuery query and metric they run, on every
instance of the server that shares its meter, even when the caller
runs many at once.

Before a statement runs, allow holds bytes for it: it adds the byte
cap to the caller's day in one atomic step, reads what was counted
before, and keeps the part of the cap the day still has room for,
giving the rest back. The statement runs under a byte cap narrowed
to what it holds, so the source's dry run refuses one that would
pass the budget and maximum_bytes_billed stops BigQuery from billing
more. When the day has no room left, allow gives the whole hold back
and refuses at once. After the statement runs, charge settles the
hold: it adds what BigQuery billed and takes back what was held, so
the day counts what was billed. A statement that failed billed
nothing, and its hold is given back.

Because each hold is taken atomically from what all earlier holds
and charges left, statements that run at the same time never hold
more, together, than the budget, and none can bill more than it
holds. The cost of that is caution: while one statement holds bytes
it will not bill, another may be narrowed or refused for them. A
process that stops between allow and charge leaves its hold counted
for the rest of the day.

A Meter keeps the count, by caller and day. Memory holds it in one
process, for tests and a server that runs alone; Collection holds it
in a Firestore collection every instance shares, one document per
caller and day, added to with Firestore's atomic increment. The
document is named by a hash of the caller's name and the day, so it
is a valid ID whatever the name holds, and carries an expiry for a
TTL policy to delete it once the day is long past.

Typical use:

    >>> import datetime
    >>> from groundwork.core import values
    >>> from groundwork.server import budget
    >>> purse = budget.Budget(values.Limits(bytes=10, budget=25))
    >>> ada = values.Principal(name="ada@example.com")
    >>> now = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    >>> held = purse.allow(ada, now)
    >>> held.limits.bytes
    10
    >>> purse.charge(ada, held, 20)
    >>> purse.allow(ada, now).limits.bytes
    5
"""

import dataclasses
import datetime
import hashlib
import threading
from collections.abc import Callable
from typing import Any, Protocol

from google.api_core import exceptions

from groundwork.core import errors
from groundwork.core import values

FIELD = "bytes"
# How long a day's count is kept after the day starts, for the TTL
# policy to delete it by.
RETENTION = datetime.timedelta(days=3)

# The Meter protocol states its contract in docstrings, so its stubs
# document returns that their bodies cannot show.
# pylint: disable=redundant-returns-doc


class Meter(Protocol):
    """Counts the bytes each caller billed, by UTC day.

    Contract:
        spend is atomic: of any number of concurrent spends for one
        caller and day, every one counts. Each returns the total
        after its own bytes were added, which may include others'.
        A spend may be negative, to give bytes back.
        spent reads the total and changes nothing; a caller and day
        never spent read 0. Callers and days are counted apart.
    """

    def spend(self, name: str, day: datetime.date, billed: int) -> int:
        """Adds bytes to a caller's count for a day.

        Args:
            name: The caller's name.
            day: The UTC day.
            billed: The bytes to add; negative to give bytes back.

        Returns:
            The day's total, these bytes included.
        """
        ...

    def spent(self, name: str, day: datetime.date) -> int:
        """Reads a caller's count for a day.

        Args:
            name: The caller's name.
            day: The UTC day.

        Returns:
            The day's total, 0 when nothing was spent.
        """
        ...


class Memory:
    """A meter held in one process's memory.

    Attributes:
        counts: Each caller's total, by name and day; a total that
            comes back to 0 is dropped.
        lock: Makes each spend atomic across threads.
    """

    def __init__(self) -> None:
        """Creates an empty meter."""
        self.counts: dict[tuple[str, datetime.date], int] = {}
        self.lock = threading.Lock()

    def spend(self, name: str, day: datetime.date, billed: int) -> int:
        """Adds bytes to a caller's count for a day.

        Args:
            name: The caller's name.
            day: The UTC day.
            billed: The bytes to add.

        Returns:
            The day's total, these bytes included.
        """
        with self.lock:
            total = self.counts.get((name, day), 0) + billed
            if total:
                self.counts[(name, day)] = total
            else:
                self.counts.pop((name, day), None)
            return total

    def spent(self, name: str, day: datetime.date) -> int:
        """Reads a caller's count for a day.

        Args:
            name: The caller's name.
            day: The UTC day.

        Returns:
            The day's total, 0 when nothing was spent.
        """
        with self.lock:
            return self.counts.get((name, day), 0)


def key(name: str, day: datetime.date) -> str:
    """Names the document that holds a caller's count for a day.

    Args:
        name: The caller's name.
        day: The UTC day.

    Returns:
        The day, then the SHA-256 of the name in hex: a valid
        Firestore document ID whatever the name holds.
    """
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()
    return f"{day.isoformat()}-{digest}"


class Collection:
    """A meter over one Firestore collection, shared by every instance.

    Each caller's day is one document holding its total in a bytes
    field. A spend merges Firestore's atomic increment into that
    field, so concurrent spends from any instance all count, then
    reads the total back. The expiry field holds the day's start plus
    RETENTION, for a Firestore TTL policy to delete old counts.

    Attributes:
        reference: The Firestore collection reference.
        increment: Builds Firestore's atomic increment of a field.
    """

    def __init__(
        self, reference: Any, increment: Callable[[int], Any]
    ) -> None:
        """Creates the meter.

        Args:
            reference: A google.cloud.firestore CollectionReference.
            increment: The google.cloud.firestore.Increment class.
        """
        self.reference = reference
        self.increment = increment

    def spend(self, name: str, day: datetime.date, billed: int) -> int:
        """Adds bytes to a caller's count for a day, atomically.

        Args:
            name: The caller's name.
            day: The UTC day.
            billed: The bytes to add.

        Returns:
            The day's total read back after the add.

        Raises:
            groundwork.core.errors.Breach: Firestore failed, so the
                bytes could not be counted.
        """
        start = datetime.datetime.combine(
            day, datetime.time(), datetime.timezone.utc
        )
        fields = {FIELD: self.increment(billed), "expiry": start + RETENTION}
        try:
            self.reference.document(key(name, day)).set(fields, merge=True)
        except exceptions.GoogleAPICallError as error:
            raise errors.Breach(
                f"the daily byte budget could not be counted: {error}"
            ) from error
        return self.spent(name, day)

    def spent(self, name: str, day: datetime.date) -> int:
        """Reads a caller's count for a day.

        Args:
            name: The caller's name.
            day: The UTC day.

        Returns:
            The day's total, 0 when no document exists.

        Raises:
            groundwork.core.errors.Breach: Firestore failed, so the
                count could not be read.
        """
        try:
            snapshot = self.reference.document(key(name, day)).get()
        except exceptions.GoogleAPICallError as error:
            raise errors.Breach(
                f"the daily byte budget could not be read: {error}"
            ) from error
        if not snapshot.exists:
            return 0
        return int(snapshot.get(FIELD) or 0)


def collection(name: str, project: str | None = None) -> Collection:
    """Builds the meter over a real Firestore collection.

    Imports the Firestore client library on first use.

    Args:
        name: The collection's name.
        project: The Google Cloud project, or None for the default.

    Returns:
        The meter.
    """
    # pylint: disable-next=import-outside-toplevel
    from google.cloud import firestore

    return Collection(
        firestore.Client(project=project).collection(name),
        firestore.Increment,
    )


def utc(moment: datetime.datetime) -> datetime.date:
    """Finds the UTC day a moment falls on.

    Args:
        moment: The moment; a naive one is read as UTC.

    Returns:
        The day.
    """
    if moment.tzinfo is None:
        return moment.date()
    return moment.astimezone(datetime.timezone.utc).date()


@dataclasses.dataclass(frozen=True, slots=True)
class Hold:
    """The bytes held for one statement until it is charged.

    Attributes:
        limits: The caps the statement runs under, its byte cap
            narrowed to what it holds when that is less.
        day: The UTC day the bytes are held on and charged to.
        held: The bytes held; 0 when no daily limit is set.
    """

    limits: values.Limits
    day: datetime.date
    held: int


class Budget:
    """Holds each caller's BigQuery bytes to the limits, by day.

    Attributes:
        limits: The caps every data call obeys; limits.bytes caps
            one statement and limits.budget one caller's UTC day, 0
            setting no daily limit.
        meter: Counts each caller's billed and held bytes, by day.
    """

    def __init__(
        self, limits: values.Limits, meter: Meter | None = None
    ) -> None:
        """Creates the budget.

        Args:
            limits: The caps every data call obeys.
            meter: Counts each caller's bytes; by default a Memory,
                which only this process sees.
        """
        self.limits = limits
        self.meter: Meter = meter or Memory()

    def allow(
        self, principal: values.Principal, moment: datetime.datetime
    ) -> Hold:
        """Holds bytes for the caller's next BigQuery statement.

        Adds the byte cap to the caller's day atomically, then gives
        back what the day has no room for, so concurrent statements
        never hold more than the budget together.

        Args:
            principal: The caller.
            moment: Now; its UTC day is the one charged.

        Returns:
            The hold: the limits, with the byte cap narrowed to what
            is left of the caller's budget for the day when that is
            less, and the bytes held.

        Raises:
            groundwork.core.errors.Breach: The caller's budget for
                the day is spent or held by statements still running,
                or the count cannot be read or written.
        """
        day = utc(moment)
        if not self.limits.budget:
            return Hold(self.limits, day, 0)
        cap = self.limits.bytes
        before = self.meter.spend(principal.name, day, cap) - cap
        left = self.limits.budget - before
        if left <= 0:
            self.meter.spend(principal.name, day, -cap)
            raise errors.Breach(
                f"the daily byte budget of {self.limits.budget} bytes"
                f" is reached: {before} bytes billed or held today (UTC)"
            )
        if left >= cap:
            return Hold(self.limits, day, cap)
        self.meter.spend(principal.name, day, left - cap)
        return Hold(dataclasses.replace(self.limits, bytes=left), day, left)

    def charge(
        self, principal: values.Principal, hold: Hold, billed: int
    ) -> None:
        """Settles a hold with the bytes its statement billed.

        Adds the billed bytes and gives back the held ones, in one
        step, so the day counts what was billed. Nothing is counted
        when no daily limit is set. A failed statement is charged 0,
        which gives its whole hold back.

        Args:
            principal: The caller.
            hold: The hold allow gave for the statement.
            billed: The bytes BigQuery billed.

        Raises:
            groundwork.core.errors.Breach: The count cannot be
                recorded.
        """
        change = max(billed, 0) - hold.held
        if self.limits.budget and change:
            self.meter.spend(principal.name, hold.day, change)
