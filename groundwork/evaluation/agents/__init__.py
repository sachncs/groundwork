# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Agents: models that write evaluation wording, checked by code.

Agents write words; code decides. A paraphraser rewords generated
questions, a synthesizer drafts questions over a surveyed schema and
two solvers on different models write SQL for each. No reply becomes
gold or a gate input until a deterministic check admits it: a
paraphrase keeps every protected term and adds no number, and dual
gold is the rows two read-only queries agree on.
"""
