# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Conformance: the contract every Meter must honour.

Each implementation's tests call verify on a fresh, empty meter.
"""

import datetime
import threading

from groundwork.server import budget

DAY = datetime.date(2026, 12, 1)
THREADS = 8
SPENDS = 25


def verify(subject: budget.Meter) -> None:
    """Asserts that a meter counts atomically, by caller and day.

    Args:
        subject: An empty meter under test.
    """
    ada, bob = "ada@example.com", "bob@example.com"
    after = DAY + datetime.timedelta(days=1)
    assert subject.spent(ada, DAY) == 0, "nothing spent reads 0"
    assert subject.spend(ada, DAY, 5) == 5, "a spend returns the total"
    assert subject.spend(ada, DAY, 7) == 12, "spends add up"
    assert subject.spent(ada, DAY) == 12, "spent reads the total"
    assert subject.spent(ada, DAY) == 12, "spent changes nothing"
    assert subject.spend(ada, DAY, -4) == 8, "a negative spend gives back"
    assert subject.spend(ada, DAY, 4) == 12
    assert subject.spent(bob, DAY) == 0, "callers are counted apart"
    assert subject.spent(ada, after) == 0, "days are counted apart"

    def spend() -> None:
        """Spends one byte many times, as one of many threads."""
        for _ in range(SPENDS):
            subject.spend(bob, after, 1)

    threads = [threading.Thread(target=spend) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert subject.spent(bob, after) == THREADS * SPENDS, "spends race"
    assert subject.spent(ada, DAY) == 12
