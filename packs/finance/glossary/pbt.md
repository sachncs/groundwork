---
type: Reference
title: PBT (profit before tax)
description: >-
  Profit or loss for the period before tax expense, after exceptional
  items.
tags: [pbt, profit before tax, profit before taxation, pre-tax profit]
status: draft
---
# PBT (profit before tax)

**PBT is the profit or loss before tax expense** for the period. It is
stated after exceptional items: where a statement shows profit before
exceptional items and tax, PBT = that profit + exceptional items.

| Taxonomy | Element |
|---|---|
| Ind AS | `ind-as:ProfitBeforeTax` |
| IFRS | `ifrs-full:ProfitLossBeforeTax` |

## How it relates to other lines

- [PAT](pat.md) = PBT − tax expense (current and deferred tax).
- Tax expense maps to `ind-as:TaxExpense` (with `ind-as:CurrentTax` and
  `ind-as:DeferredTax`) and to
  `ifrs-full:IncomeTaxExpenseContinuingOperations`.
- Exceptional items map to `ind-as:ExceptionalItemsBeforeTax`; IFRS
  has no equivalent element.

## Basis

Like PAT, PBT is reported both **standalone** and **consolidated**,
and a question must name which.
