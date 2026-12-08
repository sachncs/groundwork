-- Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
-- PAT (aggregate): the latest validated value per entity, summed.
SELECT
  'pat' AS line,
  SUM(statement.pat) AS value,
  COUNT(statement.pat) AS entities,
  @basis AS basis,
  @currency AS currency
FROM `ledger.statement` AS statement
WHERE statement.entity IN UNNEST(@entities)
  AND statement.period.`end` = @end
  AND statement.period.span = @span
  AND statement.basis = @basis
  AND statement.currency = @currency
