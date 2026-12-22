CREATE OR REFRESH STREAMING TABLE ${catalog_sales_gold}.${schema_sales_gold}.new_customers AS
-- Each customer as they arrive, with their country's VAT.
SELECT c.customer_id, n.vat_rate
FROM STREAM(${catalog_shop_silver}.${schema_shop_silver}.customers) AS c
JOIN ${catalog_sales_gold}.${schema_sales_gold}.countries AS n
  ON c.country = n.code
