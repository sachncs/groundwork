# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Server: the bundle as tools an agent calls over MCP.

The server answers search, concept, related, metric, query and about
calls, and runs retrieval's own steps for an agent that drives
retrieval itself: context, the whole harness for a question in one
call, then expand, values, joins and check. Every call runs as the
caller, shows only what the caller may see, and returns numbers only
from receipts.

The tools, by name:

    >>> from groundwork.server import server
    >>> names = [name for name, _ in server.DESCRIPTIONS]
    >>> print(" ".join(names[:6]))
    search concept related metric query about
    >>> print(" ".join(names[6:]))
    context expand values joins check
"""
