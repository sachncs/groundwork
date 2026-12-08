# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Fingerprints: the hashes that reveal how an asset changed.

Every source fingerprints its assets the same way, so a reconcile can
compare the assets of any two surveys. Identity covers the name and
creation time, structure the kind, columns, types and keys, and
meaning the descriptions, policy tags and row-level security. Each
part is a SHA-256 over a canonical JSON rendering.

Typical use:

    >>> from groundwork.core import values
    >>> from groundwork.sources import fingerprints
    >>> asset = values.Asset(source="warehouse", name="acme.orders",
    ...                      kind="table")
    >>> len(fingerprints.fingerprint(asset).identity)
    64
"""

import hashlib
import json

from groundwork.core import values


def fingerprint(asset: values.Asset) -> values.Fingerprint:
    """Computes the three hashes of an asset.

    Args:
        asset: An asset returned by a source's survey.

    Returns:
        The fingerprint. Equal assets always give equal fingerprints.
    """
    created = asset.created.isoformat() if asset.created else ""
    structure = {
        "kind": asset.kind,
        "columns": [
            [column.name, column.kind, column.key] for column in asset.columns
        ],
        "references": [
            [reference.column, reference.target, reference.field]
            for reference in asset.references
        ],
    }
    # Only columns that carry declared meaning count, so adding a bare
    # column changes the structure hash and not the meaning hash.
    meaning = {
        "description": asset.description,
        "columns": {
            column.name: [column.description, column.sensitive]
            for column in asset.columns
            if column.description or column.sensitive
        },
        "restricted": asset.restricted,
    }
    return values.Fingerprint(
        identity=digest([asset.name, created]),
        structure=digest(structure),
        meaning=digest(meaning),
    )


def digest(content: object) -> str:
    """Hashes JSON-compatible content in a canonical form.

    Args:
        content: Lists, mappings, strings, numbers and booleans.

    Returns:
        The hexadecimal SHA-256 of the sorted, compact JSON.
    """
    text = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
