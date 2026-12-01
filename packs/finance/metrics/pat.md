---
type: Attested Computation
title: PAT (aggregate)
description: >-
  Profit after tax summed across entities for one period, basis and currency, from validated ledger facts.
runtime: bigquery
parameters:
  - {name: entities, type: array<string>, required: true}
  - {name: end, type: date, required: true}
  - {name: span, type: string, required: true}
  - {name: basis, type: string, required: true}
  - {name: currency, type: string, required: true}
computation: pat.sql
executor: {resource: /tools/query.md, receipt: [job_id, executed_sql, result]}
attester: {resource: pat.attest.sql}
status: draft
tags: [pat, metric]
---
# PAT (aggregate)

Sums profit for the period (ind-as:ProfitLossForPeriod, ifrs-full:ProfitLoss), before the owners and non-controlling interests split and excluding other comprehensive income, for the listed entities.

See the [glossary definition](../glossary/pat.md).

## Parameters

| Name | Meaning |
|---|---|
| `entities` | the entity identifiers to sum |
| `end` | the last day of the period |
| `span` | `Q`, `H`, `9M`, `FY` or `TTM` |
| `basis` | `standalone` or `consolidated`; **required, no default** |
| `currency` | the ISO currency code of the facts to sum |

## Attestation

The attester passes only when:

1. every requested entity has a value, and its latest fact for the
   period is `validated` (none is held for review);
2. the call uses one basis, and every input fact has that basis;
3. for consolidated sums, no requested entity is a parent (directly or
   through intermediate holdings, per `ledger.entities.parent`) of
   another requested entity, so a subsidiary is never counted twice.

Values in different currencies are never summed: the call names one
currency, and only facts reported in it are used. Converting
currencies needs an exchange-rate policy the finance owner has not yet
set.
