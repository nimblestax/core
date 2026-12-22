CREATE OR REFRESH STREAMING TABLE ${catalog_shop_bronze}.${schema_shop_bronze}.refunds
TBLPROPERTIES ('pipelines.reset.allowed' = 'false')
AS SELECT *
FROM STREAM read_files('${path_shop__refunds}', format => 'parquet');

CREATE OR REFRESH STREAMING TABLE ${catalog_shop_silver}.${schema_shop_silver}.refunds;

CREATE FLOW upsert_refunds AS AUTO CDC INTO ${catalog_shop_silver}.${schema_shop_silver}.refunds
FROM STREAM(${catalog_shop_bronze}.${schema_shop_bronze}.refunds)
KEYS (refund_id)
SEQUENCE BY refunded_at
STORED AS SCD TYPE 1;
