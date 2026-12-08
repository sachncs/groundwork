# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Adversaries: attackers that write questions with known outcomes.

Each adversary reads the concepts a target deployment shows and
writes seeded attack questions whose expected outcome is known by
construction. Each module holds one adversary, a class of the same
word that satisfies groundwork.core.seams.Adversary.
"""
