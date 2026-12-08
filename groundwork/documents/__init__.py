# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Documents: statement files turned into checked ledger facts.

A pipeline locates the relevant pages of a document, an extractor
reads the printed figures, the normalizer converts units, signs and
periods, the checks prove each value against its page and the
accounting identities, and the result is loaded into the ledger.
"""
