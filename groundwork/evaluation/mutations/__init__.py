# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Mutations: known defects the harness must notice.

Before a harness version is trusted, each mutation damages a copy of
the bundle in one known way, and the evaluation must catch it. Each
module holds one mutation, a class of the same word that satisfies
groundwork.core.seams.Mutation.
"""
