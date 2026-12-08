# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Bridge: whether definitions help find the columns a question needs.

A corpus holds databases, each with past questions and their SQL, and
held-out questions whose SQL is gold. For every held-out question the
evaluation builds a bundle from its database, retrieves concepts for
the question's words, and scores how many of the columns the gold SQL
reads the retrieved concepts cover. Two arms are compared on the same
questions: table, one concept per table, and bridge, which adds the
definitions mined from past queries and proposed from the data
dictionary. No language model takes part anywhere.

Held-out SQL and evidence are read only by the scorer. They decide
which past queries an ablated build leaves out and score what
retrieval returns, but never reach a build: the build path is handed
past questions alone, and refuses anything else.

The modules tell the story in order: corpus reads the folder, gold
settles each held-out question, novelty measures how near its
history comes, shelves builds each arm's bundle, scoring scores
retrieval, power compares arms, haystack and replay stress the
bundle, harness runs it all and report writes it down.
"""
