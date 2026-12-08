# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Extractors: three ways to read printed figures from pages.

Each module holds one implementation of the Extractor seam: gemini
reads located page text with a language model, documentai reads table
cells from the Form Parser, and bigquery runs AI.GENERATE over an
object table. All return figures exactly as printed, so the checks can
prove every value against its page.
"""
