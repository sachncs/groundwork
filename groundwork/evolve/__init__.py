# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Evolve: learning from evaluation failures.

Each failed development trial is classified deterministically:
retrieval miss, ranking, join, metric gap, coverage gap or agent
error. The report proposes the kind of bundle edit that would fix it.
"""
