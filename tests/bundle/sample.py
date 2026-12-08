# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Sample bundles that the bundle tests write to temporary folders."""

import pathlib
from collections.abc import Mapping

ROOT = """---
okf_version: "0.3"
title: Acme
description: The Acme bundle.
license: CC-BY-4.0
---

# Acme
"""

ORDERS = """---
type: BigQuery Table
title: Orders
description: One row per order.
tags: [sales, purchases]
generated: {by: groundwork/0.1, at: 2026-11-01T00:00:00Z}
verified:
  - {by: human:ana, at: 2026-11-02}
stale_after: 2027-01-01
x-groundwork-binding:
  source: warehouse
  kind: table
  name: acme.sales.orders
---
# Orders

See [refunds](refunds.md) and [PAT](/glossary/pat.md).
"""

PAT = """---
type: Reference
title: Profit after tax
---
Profit after tax.
"""


def plant(root: pathlib.Path, files: Mapping[str, str]) -> None:
    """Writes files into a folder, creating sub-folders as needed.

    Args:
        root: The folder to write into.
        files: Each bundle-relative path with its text.
    """
    for path, text in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
