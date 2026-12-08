# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Watch: keeping the bundle true while sources change.

The watcher reconciles each source with the bundle by fingerprints,
classifies what changed, finds every dependent concept, and routes
each change to the fact lane or the review lane.
"""
