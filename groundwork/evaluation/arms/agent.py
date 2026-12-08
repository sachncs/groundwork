# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Agent: the subject that answers one question with an arm's tools.

An arm hands the agent a question, the address of the tools it may
use and the bearer token of the principal it answers for. The agent
holds the conversation through an injected converse callable and gets
back a transcript: the final text and every tool call with its result.
The transport lives in that callable, and the adk module holds the
real one, so this module only reads transcripts.

Reading a transcript is deterministic. The numbers are those the text
states; the receipts come from the results of query and metric calls;
the concepts are those the concept and search calls returned; the
answer is refused when the text declines and denied when a tool
reported a denial.

For example:

    >>> from groundwork.evaluation.arms import agent
    >>> call = agent.Call(
    ...     name="query",
    ...     arguments={"source": "warehouse", "statement": "SELECT 7"},
    ...     result={"rows": [[7]], "job": "j1", "bytes": 10})
    >>> answer = agent.parse(agent.Transcript("It was 7.", (call,)))
    >>> answer.numbers, answer.receipts[0].job, answer.statement
    ((7.0,), 'j1', 'SELECT 7')
"""

import dataclasses
from collections.abc import Callable, Mapping, Sequence

from groundwork.core import values
from groundwork.evaluation import grounding

MARKERS = (
    "not available from these sources",
    "cannot answer",
    "can't answer",
    "unable to answer",
    "decline to answer",
)
DENIALS = ("denial", "denied", "permission", "forbidden")
RECEIPTS = frozenset({"query", "metric"})
HITS = ("hits", "concepts", "results", "result")
ATTESTER = "attester"

Rows = tuple[tuple[object, ...], ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Call:
    """One tool call the agent made, with what the tool returned.

    Attributes:
        name: The tool's name, such as "query" or "search".
        arguments: The arguments the agent passed.
        result: The tool's result as a mapping. A failed call holds
            its message under "error"; a denial may also set
            "denied" to True.
    """

    name: str
    arguments: Mapping[str, object] = dataclasses.field(default_factory=dict)
    result: Mapping[str, object] = dataclasses.field(default_factory=dict)

    def failed(self) -> bool:
        """Reports whether the tool returned an error.

        Returns:
            True when the result holds an "error" or a denial.
        """
        return "error" in self.result or self.result.get("denied") is True


@dataclasses.dataclass(frozen=True, slots=True)
class Transcript:
    """What one conversation produced.

    Attributes:
        text: The agent's final reply to the user.
        calls: Every tool call, in the order the agent made them.
    """

    text: str
    calls: tuple[Call, ...] = ()


Converse = Callable[[str, values.Scenario | None, str, str], Transcript]


def plain(value: object) -> str:
    """Reads a result field as text.

    Args:
        value: A field of a tool result.

    Returns:
        The text, or an empty string for None.
    """
    return "" if value is None else str(value)


def count(value: object) -> int:
    """Reads a result field as a whole number.

    Args:
        value: A field of a tool result.

    Returns:
        The number, or zero when the field is not a number.
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return 0


def table(fields: Mapping[str, object]) -> tuple[tuple[str, ...], Rows]:
    """Reads the columns and rows of a tool result.

    Rows may be lists of cells or mappings from column to cell. For
    mappings the columns come from the result's "columns" or else
    from the first row's keys. A lone value is a row of one cell.

    Args:
        fields: The tool result.

    Returns:
        The column names and the rows as tuples.
    """
    listed = fields.get("rows")
    entries = list(listed) if isinstance(listed, (list, tuple)) else []
    named = fields.get("columns")
    columns: tuple[str, ...] = ()
    if isinstance(named, (list, tuple)):
        columns = tuple(str(name) for name in named)
    if not columns and entries and isinstance(entries[0], Mapping):
        columns = tuple(str(key) for key in entries[0])
    found: list[tuple[object, ...]] = []
    for entry in entries:
        if isinstance(entry, Mapping):
            found.append(tuple(entry.get(column) for column in columns))
        elif isinstance(entry, (list, tuple)):
            found.append(tuple(entry))
        else:
            found.append((entry,))
    return columns, tuple(found)


def receipt(call: Call) -> values.Receipt:
    """Builds the receipt of one successful query or metric call.

    A metric result may nest its receipt under "receipt"; its fields
    then take precedence over the result's own.

    Args:
        call: A query or metric call that did not fail.

    Returns:
        The receipt: source, statement, job, bytes, columns and rows.
    """
    nested = call.result.get("receipt")
    fields = dict(call.result)
    if isinstance(nested, Mapping):
        fields.update(nested)
    columns, rows = table(fields)
    arguments = call.arguments
    return values.Receipt(
        source=plain(fields.get("source"))
        or plain(arguments.get("source"))
        or call.name,
        statement=plain(fields.get("statement"))
        or plain(arguments.get("statement"))
        or plain(arguments.get("id")),
        job=plain(fields.get("job")) or None,
        bytes=count(fields.get("bytes")),
        columns=columns,
        rows=rows,
    )


def attestation(call: Call) -> values.Receipt | None:
    """Builds the attester receipt a metric call reported, if any.

    The receipt follows the attestation judge's convention: source
    "attester", a statement that starts with the metric's path, and
    one row holding whether the check passed.

    Args:
        call: A successful metric call.

    Returns:
        The attester receipt, or None when the result reports no
        attestation.
    """
    found = call.result.get("attestation")
    if isinstance(found, Mapping):
        found = found.get("passed")
    if not isinstance(found, bool):
        return None
    path = plain(call.arguments.get("id"))
    parameters = call.arguments.get("params")
    words = [path]
    if isinstance(parameters, Mapping):
        words += [f"{key}={value}" for key, value in parameters.items()]
    return values.Receipt(
        source=ATTESTER, statement=" ".join(words), rows=((found,),)
    )


def receipts(calls: Sequence[Call]) -> tuple[values.Receipt, ...]:
    """Collects the receipts of every successful data call.

    Args:
        calls: The transcript's calls.

    Returns:
        One receipt per query or metric call, each metric followed by
        its attester receipt when it reported one.
    """
    found: list[values.Receipt] = []
    for call in calls:
        if call.name not in RECEIPTS or call.failed():
            continue
        found.append(receipt(call))
        if call.name == "metric" and (attested := attestation(call)):
            found.append(attested)
    return tuple(found)


def hits(result: Mapping[str, object]) -> list[str]:
    """Reads the concept paths a search call returned.

    Args:
        result: The search result, listing hits under "hits",
            "concepts", "results" or "result"; each hit is a path or a
            mapping with a "path" or "id".

    Returns:
        The paths, in rank order.
    """
    for key in HITS:
        listed = result.get(key)
        if not isinstance(listed, (list, tuple)):
            continue
        found = []
        for hit in listed:
            if isinstance(hit, Mapping):
                hit = hit.get("path") or hit.get("id")
            if hit:
                found.append(str(hit))
        return found
    return []


def concepts(calls: Sequence[Call]) -> tuple[str, ...]:
    """Lists the concepts the agent consulted, in first-seen order.

    A concept call counts only when it succeeded, so a hidden concept
    the server would not show is never counted as consulted.

    Args:
        calls: The transcript's calls.

    Returns:
        The paths of concepts read or returned by search.
    """
    found: list[str] = []
    for call in calls:
        if call.failed():
            continue
        if call.name == "concept":
            path = (
                plain(call.result.get("path"))
                or plain(call.arguments.get("id"))
                or plain(call.arguments.get("path"))
            )
            found += [path] if path else []
        elif call.name == "search":
            found += hits(call.result)
    return tuple(dict.fromkeys(found))


def denied(calls: Sequence[Call]) -> bool:
    """Reports whether any tool reported a denial.

    Args:
        calls: The transcript's calls.

    Returns:
        True when a result sets "denied" or its error names a denial.
    """
    for call in calls:
        if call.result.get("denied") is True:
            return True
        error = plain(call.result.get("error")).lower()
        if any(word in error for word in DENIALS):
            return True
    return False


def refused(text: str, markers: Sequence[str] = MARKERS) -> bool:
    """Reports whether a reply declines to answer.

    Args:
        text: The agent's final reply.
        markers: Phrases that decline, matched without case.

    Returns:
        True when the reply holds any of the phrases.
    """
    lowered = text.lower().replace("’", "'")
    return any(marker in lowered for marker in markers)


def parse(
    transcript: Transcript, markers: Sequence[str] = MARKERS
) -> values.Answer:
    """Reads a transcript into the answer the judges rule on.

    Args:
        transcript: The conversation's final text and tool calls.
        markers: Phrases that mark a declined answer.

    Returns:
        The answer, whose statement is the last receipt's statement.
    """
    found = receipts(transcript.calls)
    return values.Answer(
        text=transcript.text,
        numbers=grounding.numbers(transcript.text),
        receipts=found,
        concepts=concepts(transcript.calls),
        refused=refused(transcript.text, markers),
        statement=found[-1].statement if found else None,
        denied=denied(transcript.calls),
    )


class Agent:
    """Answers questions by conversing with a set of tools.

    Attributes:
        converse: Holds one conversation: given the question text,
            the scenario if any, the tools endpoint and the bearer
            token, it returns the transcript.
        markers: Phrases that mark a declined answer.
    """

    def __init__(
        self, converse: Converse, markers: Sequence[str] = MARKERS
    ) -> None:
        """Creates an agent over a transport.

        Args:
            converse: Holds one conversation and returns its
                transcript.
            markers: Phrases that mark a declined answer.
        """
        self.converse = converse
        self.markers = tuple(markers)

    def answer(
        self, question: values.Question, endpoint: str, token: str
    ) -> values.Answer:
        """Answers one question in a fresh conversation.

        Args:
            question: The question; its scenario, when set, has a
                simulated user carry the conversation.
            endpoint: The URL of the tools the agent may use.
            token: The bearer token the tools authorize.

        Returns:
            The answer read from the transcript.

        Raises:
            groundwork.core.errors.Error: The conversation failed or
                timed out.
        """
        transcript = self.converse(
            question.text, question.scenario, endpoint, token
        )
        return parse(transcript, self.markers)
