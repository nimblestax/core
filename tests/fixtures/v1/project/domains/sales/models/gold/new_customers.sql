-- Each customer as they arrive, with their country's VAT.
SELECT c.customer_id, n.vat_rate
FROM STREAM(shop.silver.customers) AS c
JOIN sales.gold.countries AS n
  ON c.country = n.code
