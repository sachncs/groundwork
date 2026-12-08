# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""The only Google scopes any credentials mode ever requests.

Every mode in this chapter issues credentials with exactly these
scopes, so no data call can write, whatever roles the identity holds.

Typical use:

    >>> all(scope.endswith(("readonly", "read", "read_only"))
    ...     for scope in READONLY)
    True
"""

READONLY = (
    "https://www.googleapis.com/auth/bigquery.readonly",
    "https://www.googleapis.com/auth/logging.read",
    "https://www.googleapis.com/auth/devstorage.read_only",
)
