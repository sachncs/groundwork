# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: the bridge evaluation, over tiny hand-built corpora.

make writes one corpus with a single small shop database, its data
dictionary, four past questions, five held-out ones (two of them
noisy) and one gold mapping. The held-out SQL and evidence carry
the word CANARY, which must never reach a bundle.
"""

import json
import pathlib
import sqlite3

CANARY = "quokkacanary"
SCHEMA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY, name TEXT, status INTEGER, region TEXT
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY, customer INTEGER REFERENCES customers (id),
    amount REAL, state TEXT, placed TEXT
);
INSERT INTO customers VALUES
    (1, 'Ana', 1, 'North'), (2, 'Ben', 0, 'South'),
    (3, 'Cy', 1, 'South'), (4, 'Di', 0, 'North');
INSERT INTO orders VALUES
    (1, 1, 10.0, 'D', '2026-01-02'), (2, 1, 20.0, 'O', '2026-02-03'),
    (3, 3, 5.0, 'D', '2026-03-04'), (4, 2, 7.5, 'O', '2026-04-05');
"""
DESCRIPTIONS = {
    "customers": (
        "column,description,values\n"
        'status,Account status.,"1 = active, 0 = inactive"\n'
        "region,Where the customer lives.,\n"
    ),
    "orders": (
        "column,description,values\n"
        "state,Where the order stands.,"
        "\"'D' means delivered, 'O' means open\"\n"
        "amount,Order value.,\n"
    ),
}
QUESTIONS = (
    (
        "h1",
        "How many active customers are there?",
        "SELECT COUNT(*) FROM customers WHERE status = 1",
        "active customers refers to status = 1",
        "history",
    ),
    (
        "h2",
        "List the names of active customers.",
        "SELECT name FROM customers WHERE status = 1",
        "",
        "history",
    ),
    (
        "h3",
        "What is the total amount of delivered orders?",
        "SELECT SUM(amount) FROM orders WHERE state = 'D'",
        "delivered orders refers to state = 'D'",
        "history",
    ),
    (
        "h4",
        "Which regions do customers live in?",
        "SELECT DISTINCT region FROM customers",
        "",
        "history",
    ),
    (
        "t1",
        "What is the total amount spent by active customers?",
        "SELECT SUM(o.amount) FROM orders AS o JOIN customers AS c"
        " ON o.customer = c.id WHERE c.status = 1",
        "active customers refers to status = 1",
        "test",
    ),
    (
        "t2",
        "When was the latest open order placed?",
        "SELECT MAX(placed) FROM orders WHERE state = 'O'",
        "open orders refers to state = 'O'",
        "test",
    ),
    (
        "t3",
        "Name the customers from Atlantis.",
        "SELECT name FROM customers WHERE region = 'Atlantis'",
        "",
        "test",
    ),
    (
        "t4",
        "Show the nope of customers.",
        "SELECT nope FROM customers",
        "",
        "test",
    ),
    (
        "t5",
        "List every customer name.",
        f"SELECT name FROM customers WHERE name <> '{CANARY}'",
        f"{CANARY} means nothing",
        "test",
    ),
)
MAPPINGS = (
    {
        "concept": "active customers",
        "database": "shop",
        "columns": ["customers.status"],
        "expression": "customers.status = 1",
    },
    {
        "concept": "big spenders",
        "database": "elsewhere",
        "columns": ["clients.spend"],
        "expression": "",
    },
)


def make(root: pathlib.Path, mappings: bool = True) -> pathlib.Path:
    """Writes the tiny shop corpus.

    Args:
        root: An empty folder to write it in.
        mappings: False to leave out mappings.jsonl.

    Returns:
        The corpus folder, the same root.
    """
    folder = root / "databases" / "shop"
    (folder / "descriptions").mkdir(parents=True)
    connection = sqlite3.connect(folder / "shop.sqlite")
    connection.executescript(SCHEMA)
    connection.commit()
    connection.close()
    for table, text in DESCRIPTIONS.items():
        file = folder / "descriptions" / f"{table}.csv"
        file.write_text(text, encoding="utf-8")
    lines = [
        json.dumps(
            {
                "id": name,
                "database": "shop",
                "question": question,
                "sql": sql,
                "evidence": evidence,
                "split": split,
            }
        )
        for name, question, sql, evidence, split in QUESTIONS
    ]
    (root / "questions.jsonl").write_text(
        "\n".join(lines) + "\n\n", encoding="utf-8"
    )
    if mappings:
        (root / "mappings.jsonl").write_text(
            "".join(json.dumps(entry) + "\n" for entry in MAPPINGS),
            encoding="utf-8",
        )
    return root
