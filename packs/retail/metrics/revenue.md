---
type: Attested Computation
title: Revenue (net)
description: Net revenue for a set of stores between two dates.
runtime: bigquery
parameters:
  - {name: stores, type: array<string>, required: true}
  - {name: start, type: date, required: true}
  - {name: end, type: date, required: true}
  - {name: currency, type: string, required: true}
computation: revenue.sql
executor: {resource: /tools/query.md, receipt: [job_id, executed_sql, result]}
attester: {resource: revenue.attest.sql}
status: draft
tags: [revenue, metric]
---
# Revenue (net)

Sums completed order value less refunds, per the
[glossary definition](../glossary/revenue.md). The attester passes
only when no order in the window has an unknown status and every
order uses the requested currency.
