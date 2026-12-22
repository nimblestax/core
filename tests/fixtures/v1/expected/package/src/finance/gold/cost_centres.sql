CREATE OR REFRESH MATERIALIZED VIEW ${catalog_finance_gold}.${schema_finance_gold}.cost_centres
AS SELECT
  CAST(`id` AS INT) AS `id`,
  CAST(`label` AS STRING) AS `label`
FROM VALUES
  (NULL, NULL)
AS seed(`id`, `label`)
WHERE false;
