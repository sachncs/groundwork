-- Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
-- Proves a net revenue result: every order in the window has a known
-- status and the requested currency.
SELECT
  COUNTIF(orders.status NOT IN ('completed', 'refunded', 'cancelled'))
    = 0 AS known,
  COUNTIF(orders.currency != @currency) = 0 AS single,
  COUNTIF(orders.status NOT IN ('completed', 'refunded', 'cancelled'))
    = 0 AND COUNTIF(orders.currency != @currency) = 0 AS passed
FROM `sales.orders` AS orders
WHERE orders.store IN UNNEST(@stores)
  AND orders.day BETWEEN @start AND @end
