# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Server: the bundle as tools an agent calls over MCP.

The server answers search, concept, related, metric, query and about
calls. Every call runs as the caller, shows only what the caller may
see, and returns numbers only from receipts.

The tools, by name:

    >>> from groundwork.server import server
    >>> [name for name, _ in server.DESCRIPTIONS]
    ['search', 'concept', 'related', 'metric', 'query', 'about']
"""
