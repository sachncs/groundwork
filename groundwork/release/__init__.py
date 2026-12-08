# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Release: the gate and the deploy.

The gate admits a bundle only when its holdout evaluation shows no
credible regression and every access case passes. A release then
ships the server and the job image with the bundle pinned by commit.
"""
