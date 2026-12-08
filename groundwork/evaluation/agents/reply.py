# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Reply: reading a writer's JSON answer, without trusting it.

Every agent asks its writer for a JSON object. A real writer checks
the shape before returning, but a reply is read again here, so a
malformed one is an error the agent records rather than a crash.

For example:

    >>> from groundwork.evaluation.agents import reply
    >>> reply.read('```json {"sql": "SELECT 1"} ```')
    {'sql': 'SELECT 1'}
"""

import json
import re

from groundwork.core import errors

FENCE = re.compile(r"^```[A-Za-z]*\s*(.*?)\s*```$", re.DOTALL)


def read(text: str) -> dict[str, object]:
    """Reads a reply as one JSON object.

    A Markdown code fence around the JSON is removed first.

    Args:
        text: The writer's reply.

    Returns:
        The object.

    Raises:
        groundwork.core.errors.Invalid: The reply is not a JSON
            object.
    """
    stripped = text.strip()
    match = FENCE.match(stripped)
    if match is not None:
        stripped = match.group(1)
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as failure:
        raise errors.Invalid(f"the reply is not JSON: {failure}") from failure
    if not isinstance(parsed, dict):
        raise errors.Invalid("the reply is not a JSON object")
    return {str(key): value for key, value in parsed.items()}
