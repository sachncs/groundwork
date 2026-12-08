-- Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
-- PBT (aggregate): the latest validated value per entity, summed.
SELECT
  'pbt' AS line,
  SUM(statement.pbt) AS value,
  COUNT(statement.pbt) AS entities,
  @basis AS basis,
  @currency AS currency
FROM `ledger.statement` AS statement
WHERE statement.entity IN UNNEST(@entities)
  AND statement.period.`end` = @end
  AND statement.period.span = @span
  AND statement.basis = @basis
  AND statement.currency = @currency
