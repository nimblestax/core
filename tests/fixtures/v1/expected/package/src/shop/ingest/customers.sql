CREATE OR REFRESH STREAMING TABLE ${catalog_shop_bronze}.${schema_shop_bronze}.customers
TBLPROPERTIES ('pipelines.reset.allowed' = 'false')
AS SELECT *
FROM STREAM read_files('${path_shop__customers}', format => 'csv');

CREATE OR REFRESH STREAMING TABLE ${catalog_shop_silver}.${schema_shop_silver}.customers
AS SELECT *
FROM STREAM(${catalog_shop_bronze}.${schema_shop_bronze}.customers);
