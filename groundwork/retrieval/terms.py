# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Terms: the words, literals and numbers a question carries.

Retrieval's first move is to read the question. Its words are the
lowercase runs of letters and digits that are not filler, each with
a plural ending dropped, so "orders" meets "order". Its literals
are what it names exactly: a quoted phrase, a run of capitalized
words past the first word, or a token that mixes digits with other
characters such as a date. Its numbers are the plain numbers it
states. No model reads anything.

Typical use:

    >>> from groundwork.retrieval import terms
    >>> found = terms.extract(
    ...     "How many shops in Little Harbour opened after 1990?")
    >>> found.words
    ('shop', 'little', 'harbour', 'opened', '1990')
    >>> found.literals
    ('Little Harbour',)
    >>> found.numbers
    ('1990',)
"""

import dataclasses
import re

WORD = re.compile(r"[a-z0-9]+")
QUOTED = re.compile(r"'([^']{1,80})'|\"([^\"]{1,80})\"")
TOKEN = re.compile(r"[A-Za-z0-9][\w\-/.:%]*[\w%]|[A-Za-z0-9]")
NUMBER = re.compile(r"^-?\d+(\.\d+)?%?$")
MIXED = re.compile(r"^(?=.*\d)(?=.*[^\d.]).+$")
JOINERS = frozenset(("of", "and", "the", "de"))
STOP = frozenset("""
    a about above after all also among an and any are as at be been
    before being below between both but by can could did do does
    each either every for from give had has have how if in into is it
    its list many may me more most much my nor not of on only or other
    our out over per please provide show so some such tell than that
    the their them then there these they this those through to under
    up us was we were what when where which while who whom whose why
    will with within without would you your
    """.split())


@dataclasses.dataclass(frozen=True, slots=True)
class Terms:
    """What one question carries, read without a model.

    Attributes:
        words: Its words, filler left out and plurals dropped, in
            order, each once.
        literals: What it names exactly, in order, each once.
        numbers: The plain numbers it states, in order, each once.
    """

    words: tuple[str, ...] = ()
    literals: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()


def stem(word: str) -> str:
    """Drops a plural ending, so "customers" meets "customer".

    Args:
        word: A lowercase word.

    Returns:
        For a word longer than three letters, "ies" written "y", or
        else a trailing "s" dropped unless it ends in "ss"; any other
        word as it is.
    """
    if len(word) <= 3 or word.endswith("ss"):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    return word.removesuffix("s")


def words(text: str) -> tuple[str, ...]:
    """Reads the telling words of any text.

    Args:
        text: Any text: a question, a column's name or description.

    Returns:
        Its lowercase words, filler left out and plurals dropped, in
        order, each once. A name such as "AvgOrderValue" or "order_id"
        is split at its case changes and underscores first.
    """
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    found = (stem(word) for word in WORD.findall(spaced.lower()))
    return tuple(dict.fromkeys(word for word in found if word not in STOP))


def capitals(tokens: list[str]) -> list[str]:
    """Finds the runs of capitalized words past the first word.

    Args:
        tokens: The question's tokens, in order.

    Returns:
        Each run of tokens that start with a capital letter, joined
        by spaces; "of", "and", "the" or "de" between two capitalized
        words stays in the run, as in "Bank of Little Harbour". A run of
        one filler word is left out.
    """
    runs: list[list[str]] = []
    current: list[str] = []
    for place, token in enumerate(tokens):
        if place > 0 and token[0].isupper():
            current.append(token)
            continue
        following = tokens[place + 1 : place + 2]
        if (
            current
            and token in JOINERS
            and following
            and following[0][0].isupper()
        ):
            current.append(token)
            continue
        if current:
            runs.append(current)
        current = []
    if current:
        runs.append(current)
    return [
        " ".join(run)
        for run in runs
        if not (len(run) == 1 and run[0].lower() in STOP)
    ]


def extract(question: str) -> Terms:
    """Reads a question's words, literals and numbers.

    Args:
        question: The question's words.

    Returns:
        The terms.
    """
    tokens = TOKEN.findall(question)
    quoted = [first or second for first, second in QUOTED.findall(question)]
    mixed = [
        token
        for token in tokens
        if MIXED.match(token) and not NUMBER.match(token)
    ]
    literals = [*quoted, *capitals(tokens), *mixed]
    numbers = [token for token in tokens if NUMBER.match(token)]
    return Terms(
        words=words(question),
        literals=tuple(dict.fromkeys(literals)),
        numbers=tuple(dict.fromkeys(numbers)),
    )
