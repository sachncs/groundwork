-- Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
-- Assertions over the facts one statement document loaded into the
-- ledger. Run as a script with @document set to the document digest.
-- Each assertion fails the script, naming the rule that broke. Only
-- facts still marked validated are checked; review rows are held.

-- V2: pbt - tax (+ discontinued operations) = pat, within one unit
-- of the reported scale.
ASSERT NOT EXISTS (
  WITH
    units AS (
      SELECT scale, factor
      FROM UNNEST([
        STRUCT('units' AS scale, 1 AS factor),
        ('thousands', 1000),
        ('lakhs', 100000),
        ('millions', 1000000),
        ('crores', 10000000)])
    ),
    lines AS (
      SELECT facts.entity, facts.basis, facts.period, facts.line,
        facts.value, units.factor
      FROM `ledger.facts` AS facts
      JOIN units USING (scale)
      WHERE facts.document = @document AND facts.status = 'validated'
    )
  SELECT 1
  FROM lines
  GROUP BY entity, basis, period.start, period.`end`, period.span
  HAVING COUNTIF(line = 'pbt') = 1
    AND COUNTIF(line = 'tax') = 1
    AND COUNTIF(line = 'pat') = 1
    AND ABS(
      SUM(IF(line = 'pbt', value, 0))
      - SUM(IF(line = 'tax', value, 0))
      + SUM(IF(line = 'discontinued', value, 0))
      - SUM(IF(line = 'pat', value, 0))) > MAX(factor)
) AS 'V2: pbt less tax differs from pat by more than one unit';

-- V3: owners + minority = pat, for consolidated results that report
-- the split.
ASSERT NOT EXISTS (
  WITH
    units AS (
      SELECT scale, factor
      FROM UNNEST([
        STRUCT('units' AS scale, 1 AS factor),
        ('thousands', 1000),
        ('lakhs', 100000),
        ('millions', 1000000),
        ('crores', 10000000)])
    ),
    lines AS (
      SELECT facts.entity, facts.basis, facts.period, facts.line,
        facts.value, units.factor
      FROM `ledger.facts` AS facts
      JOIN units USING (scale)
      WHERE facts.document = @document AND facts.status = 'validated'
    )
  SELECT 1
  FROM lines
  GROUP BY entity, basis, period.start, period.`end`, period.span
  HAVING COUNTIF(line = 'owners') = 1
    AND COUNTIF(line = 'minority') = 1
    AND COUNTIF(line = 'pat') = 1
    AND ABS(
      SUM(IF(line = 'owners', value, 0))
      + SUM(IF(line = 'minority', value, 0))
      - SUM(IF(line = 'pat', value, 0))) > MAX(factor)
) AS 'V3: owners plus minority differs from pat';

-- V4: pbt = profit before exceptional items and tax + exceptional
-- items (+ share of associates), when the statement reports them.
ASSERT NOT EXISTS (
  WITH
    units AS (
      SELECT scale, factor
      FROM UNNEST([
        STRUCT('units' AS scale, 1 AS factor),
        ('thousands', 1000),
        ('lakhs', 100000),
        ('millions', 1000000),
        ('crores', 10000000)])
    ),
    lines AS (
      SELECT facts.entity, facts.basis, facts.period, facts.line,
        facts.value, units.factor
      FROM `ledger.facts` AS facts
      JOIN units USING (scale)
      WHERE facts.document = @document AND facts.status = 'validated'
    )
  SELECT 1
  FROM lines
  GROUP BY entity, basis, period.start, period.`end`, period.span
  HAVING COUNTIF(line = 'ordinary') = 1
    AND COUNTIF(line = 'exceptional') = 1
    AND COUNTIF(line = 'pbt') = 1
    AND ABS(
      SUM(IF(line = 'ordinary', value, 0))
      + SUM(IF(line = 'exceptional', value, 0))
      + SUM(IF(line = 'associates', value, 0))
      - SUM(IF(line = 'pbt', value, 0))) > MAX(factor)
) AS 'V4: exceptional items do not reconcile to pbt';

-- V5: the four quarters of a year sum to the full year, unless a
-- quarter is a derived balancing figure.
ASSERT NOT EXISTS (
  WITH
    units AS (
      SELECT scale, factor
      FROM UNNEST([
        STRUCT('units' AS scale, 1 AS factor),
        ('thousands', 1000),
        ('lakhs', 100000),
        ('millions', 1000000),
        ('crores', 10000000)])
    ),
    lines AS (
      SELECT facts.entity, facts.basis, facts.period, facts.line,
        facts.value, units.factor
      FROM `ledger.facts` AS facts
      JOIN units USING (scale)
      WHERE facts.document = @document AND facts.status = 'validated'
    ),
    years AS (
      SELECT * FROM lines WHERE period.span = 'FY'
    ),
    quarters AS (
      SELECT years.entity, years.basis, years.line,
        ANY_VALUE(years.value) AS annual,
        MAX(years.factor) AS factor,
        COUNT(DISTINCT lines.period.start) AS reported,
        SUM(lines.value) AS summed,
        LOGICAL_OR(lines.period.derived) AS derived
      FROM years
      JOIN lines
        ON lines.entity = years.entity
        AND lines.basis = years.basis
        AND lines.line = years.line
        AND lines.period.span = 'Q'
        AND lines.period.start >= years.period.start
        AND lines.period.`end` <= years.period.`end`
      GROUP BY years.entity, years.basis, years.line,
        years.period.start, years.period.`end`, years.period.span,
        years.period.derived
    )
  SELECT 1
  FROM quarters
  WHERE reported = 4 AND NOT derived AND ABS(summed - annual) > factor
) AS 'V5: quarters do not sum to the full year';
