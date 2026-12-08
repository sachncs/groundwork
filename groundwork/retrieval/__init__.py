# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Retrieval: finding the right concept without a vector store.

An in-memory index scores concepts by their words and links. Search
ranks the hits by status, trust and freshness, and exact names skip
the search entirely.
"""
