---
type: Reference
title: Profit attributable to owners of the parent
description: >-
  The share of consolidated profit for the period that belongs to the
  owners of the parent, after non-controlling interests.
tags: [owners, attributable to owners, attributable to equity holders, owners of the parent]
status: draft
---
# Profit attributable to owners of the parent

The part of consolidated [PAT](pat.md) that belongs to the owners of
the parent. The rest belongs to non-controlling interests (minority
interest):

PAT = owners + non-controlling interests.

**This is not PAT.** A question about PAT is answered with the total
before this split; a question about the owners' share is answered
with this concept.

| Taxonomy | Owners of the parent | Non-controlling interests |
|---|---|---|
| Ind AS | `ind-as:ProfitOrLossAttributableToOwnersOfParent` and `ind-as:ProfitLossAttributableToOwnersOfParent` (both are in use; map both) | `ind-as:ProfitOrLossAttributableToNonControllingInterests` |
| IFRS | `ifrs-full:ProfitLossAttributableToOwnersOfParent` | `ifrs-full:ProfitLossAttributableToNoncontrollingInterests` |

The split is reported only for **consolidated** results; standalone
results have no non-controlling interests.
