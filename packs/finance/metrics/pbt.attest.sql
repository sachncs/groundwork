-- Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
-- Proves a PBT (aggregate) result may be trusted. Returns one row; the
-- result is attested only when passed is true.
WITH RECURSIVE
  requested AS (
    SELECT DISTINCT entity FROM UNNEST(@entities) AS entity
  ),
  inputs AS (
    SELECT facts.entity, facts.basis, facts.currency, facts.status
    FROM `ledger.facts` AS facts
    JOIN requested USING (entity)
    WHERE facts.line = 'pbt'
      AND facts.period.`end` = @end
      AND facts.period.span = @span
      AND facts.basis = @basis
      AND facts.currency = @currency
    QUALIFY ROW_NUMBER() OVER (
      PARTITION BY facts.entity ORDER BY facts.loaded DESC) = 1
  ),
  ancestry AS (
    SELECT entities.entity, entities.parent
    FROM `ledger.entities` AS entities
    JOIN requested USING (entity)
    WHERE entities.parent IS NOT NULL
    UNION ALL
    SELECT ancestry.entity, entities.parent
    FROM ancestry
    JOIN `ledger.entities` AS entities
      ON entities.entity = ancestry.parent
    WHERE entities.parent IS NOT NULL
  ),
  verdict AS (
    SELECT
      (SELECT COUNT(*) FROM requested)
        = (SELECT COUNTIF(status = 'validated') FROM inputs)
        AS validated,
      @basis IN ('standalone', 'consolidated')
        AND (SELECT COUNT(DISTINCT basis) FROM inputs) <= 1
        AS single,
      @basis = 'standalone' OR NOT EXISTS (
        SELECT 1
        FROM ancestry
        JOIN requested ON requested.entity = ancestry.parent
      ) AS separate
  )
SELECT
  validated,
  single,
  separate,
  validated AND single AND separate AS passed
FROM verdict
