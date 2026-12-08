-- Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
-- Net revenue: completed orders less refunds, in one currency.
SELECT
  SUM(IF(orders.status = 'completed', orders.amount, 0))
    - SUM(IF(orders.status = 'refunded', orders.amount, 0)) AS revenue
FROM `sales.orders` AS orders
WHERE orders.store IN UNNEST(@stores)
  AND orders.day BETWEEN @start AND @end
  AND orders.currency = @currency
