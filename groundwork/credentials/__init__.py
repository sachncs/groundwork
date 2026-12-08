# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Credentials: who a data call runs as.

Three modes issue read-only Google credentials for a principal:
service (one account, development only), group (an impersonated
account per group) and user (the caller's own delegated grant, kept in
the vault). The server holds no data permissions of its own.
"""
