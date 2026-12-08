# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Schema: the judge of structured output.

The answer's text must be JSON that matches the schema in the gold
value. Only a small subset of JSON Schema is understood, enough for a
pack's output formats: "type" (a name or a list of names),
"required" and "properties", nested to any depth.

For example:

    >>> from groundwork.core import values
    >>> from groundwork.evaluation.judges import schema
    >>> shape = {"type": "object", "required": ["pat"],
    ...          "properties": {"pat": {"type": "number"}}}
    >>> question = values.Question(
    ...     name="q", text="PAT as JSON", family="format",
    ...     judge="schema", gold=values.Gold(kind="outcome", value=shape))
    >>> trial = values.Trial(question=question, arm="full")
    >>> answer = values.Answer(text='{"pat": "high"}')
    >>> schema.Schema().rule(trial, answer).reason
    '$.pat is not number'
"""

import json
import types
from collections.abc import Mapping

from groundwork.core import errors
from groundwork.core import values

KINDS: Mapping[str, tuple[type, ...]] = types.MappingProxyType(
    {
        "object": (dict,),
        "array": (list,),
        "string": (str,),
        "number": (int, float),
        "integer": (int,),
        "boolean": (bool,),
        "null": (type(None),),
    }
)


def typed(value: object, kind: str) -> bool:
    """Reports whether a JSON value has a schema type.

    Args:
        value: A parsed JSON value.
        kind: A JSON Schema type name.

    Returns:
        True when the value has the type. Booleans are not numbers.

    Raises:
        groundwork.core.errors.Invalid: The type name is unknown.
    """
    if kind not in KINDS:
        raise errors.Invalid(f"unknown schema type {kind!r}")
    if isinstance(value, bool) and kind != "boolean":
        return False
    return isinstance(value, KINDS[kind])


def violations(value: object, shape: object, path: str) -> list[str]:
    """Lists every way a JSON value breaks a schema.

    Args:
        value: A parsed JSON value.
        shape: The schema for the value.
        path: Where the value sits, as "$" or "$.field".

    Returns:
        One message per violation, empty when the value matches.

    Raises:
        groundwork.core.errors.Invalid: The schema is malformed.
    """
    if not isinstance(shape, Mapping):
        raise errors.Invalid(f"schema at {path} is {shape!r}")
    kinds = shape.get("type")
    if kinds is not None:
        names = [kinds] if isinstance(kinds, str) else list(kinds)
        if not any(typed(value, name) for name in names):
            either = " or ".join(names)
            return [f"{path} is not {either}"]
    if not isinstance(value, dict):
        return []
    found = [
        f"{path}.{field} is missing"
        for field in shape.get("required", ())
        if field not in value
    ]
    for field, inner in dict(shape.get("properties", {})).items():
        if field in value:
            found.extend(violations(value[field], inner, f"{path}.{field}"))
    return found


class Schema:
    """Rules that the answer text is JSON matching the gold schema.

    Attributes:
        name: The judge's name, as questions refer to it.
    """

    name = "schema"

    def rule(
        self, trial: values.Trial, answer: values.Answer
    ) -> values.Verdict:
        """Rules whether the answer is JSON that matches the schema.

        Args:
            trial: The trial being judged.
            answer: What the system under test returned.

        Returns:
            The verdict, listing the violations when it fails.

        Raises:
            groundwork.core.errors.Invalid: The schema is malformed.
        """
        shape = trial.question.gold.value
        try:
            parsed = json.loads(answer.text)
        except json.JSONDecodeError as error:
            found = [f"the answer is not JSON: {error.msg}"]
        else:
            found = violations(parsed, shape, "$")
        return values.Verdict(
            trial=trial,
            judge=self.name,
            passed=not found,
            reason="; ".join(found) or "the answer matches the schema",
            answer=answer,
        )
