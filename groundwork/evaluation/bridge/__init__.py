# Copyright 2026 The Groundwork Authors. All rights reserved.
"""Bridge: whether definitions help find the columns a question needs.

A corpus holds databases, each with past questions and their SQL, and
held-out questions whose SQL is gold. For every held-out question the
evaluation builds a bundle from its database, retrieves concepts for
the question's words, and scores how many of the columns the gold SQL
reads the retrieved concepts cover. Two arms are compared on the same
questions: table, one concept per table, and bridge, which adds the
definitions mined from past queries and proposed from the data
dictionary. No language model takes part anywhere.

Held-out SQL and evidence are read only by the scorer, after every
bundle the build path needs has been decided; the build path sees
past questions alone.
"""
