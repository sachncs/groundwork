# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Sources: the systems data lives in, surveyed and queried in place.

Each module holds one Source: bigquery, logs, storage and xbrl. Every
source surveys metadata only, fingerprints what it holds, re-checks
the facts a bundle asserts, and runs read-only queries with the
caller's own credentials.

Typical use:

    >>> from groundwork.sources import storage
    >>> storage.split("gs://acme/raw/")
    ('acme', 'raw/')
"""
