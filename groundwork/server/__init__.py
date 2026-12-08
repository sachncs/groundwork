# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Server: the bundle as tools an agent calls over MCP.

The server answers search, concept, related, metric, query and about
calls, and runs retrieval's own steps for an agent that drives
retrieval itself: expand, values, joins and check. Every call runs
as the caller, shows only what the caller may see, and returns
numbers only from receipts.

The tools, by name:

    >>> from groundwork.server import server
    >>> print(" ".join(name for name, _ in server.DESCRIPTIONS))
    search concept related metric query about expand values joins check
"""
