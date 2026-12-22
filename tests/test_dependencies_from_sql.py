"""A Gold Model's reads come only from its SQL, and anything Nimblestax can't read is an error."""

import json
import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nimblestax import sql
from nimblestax.cli import app

ORDERS = ("shop", "silver", "orders")  # As the SQL writes it.
MODEL_SQL = "domains/sales/models/gold/fct_orders.sql"

runner = CliRunner()


def nsx(project: Path, *args: str):
    return runner.invoke(app, [*args, "--project", str(project)])


@pytest.fixture
def project(tmp_path: Path) -> Path:
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    return tmp_path


def write_model(project: Path, query: str) -> None:
    (project / MODEL_SQL).write_text(query)


def failures(project: Path) -> list[dict]:
    result = nsx(project, "validate", "--json")
    assert result.exit_code == 1, result.output
    return json.loads(result.stdout)["diagnostics"]


def test_a_cte_an_alias_and_a_stream_over_one_logical_name_are_one_read():
    query = """
        WITH recent AS (SELECT * FROM STREAM(shop.silver.orders) AS o)
        SELECT r.order_id FROM recent AS r
    """

    assert sql.reads(query) == {ORDERS}


def test_a_stream_read_compiles_to_the_real_table(project: Path):
    write_model(project, "SELECT order_id FROM STREAM(shop.silver.orders)")

    result = nsx(project, "compile", "--env", "dev")

    assert result.exit_code == 0, result.output
    assert "FROM STREAM(dev_shop.silver.orders)" in result.stdout


def test_a_computed_table_name_fails_with_its_own_rule(project: Path):
    write_model(project, "SELECT *\nFROM IDENTIFIER('shop.silver.' || :entity)")

    [failure] = failures(project)

    assert failure["rule"] == "NSX204"
    assert failure["name"] == "computed-table-name"
    assert failure["file"] == MODEL_SQL
    assert failure["line"] == 2
    assert "Logical Name" in failure["fix"]


def test_sql_that_does_not_parse_fails_with_its_own_rule(project: Path):
    write_model(project, "SELECT order_id,\nFROM WHERE")

    [failure] = failures(project)

    assert failure["rule"] == "NSX203"
    assert failure["name"] == "unparseable-sql"
    assert failure["line"] == 2
    assert failure["fix"]


def test_a_second_statement_fails_rather_than_hiding_its_reads(project: Path):
    write_model(project, "SELECT * FROM shop.silver.orders;\nSELECT * FROM shop.silver.nope")

    [failure] = failures(project)

    assert failure["rule"] == "NSX203"


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("SELECT *\nFROM orders", "orders"),
        ("SELECT *\nFROM silver.orders", "silver.orders"),
        ("WITH orders AS (\nSELECT * FROM orders)\nSELECT * FROM orders", "orders"),
    ],
)
def test_a_name_that_is_neither_a_cte_nor_a_logical_name_is_unresolved(
    project: Path, query: str, name: str
):
    write_model(project, query)

    [failure] = failures(project)

    assert failure["rule"] == "NSX201"
    assert failure["line"] == 2
    assert f"`{name}`" in failure["message"]
    assert "a Logical Name, such as shop.silver.orders" in failure["fix"]


def test_ordinary_sql_with_ctes_and_aliases_validates(project: Path):
    write_model(
        project,
        """
        WITH recent AS (SELECT * FROM STREAM(shop.silver.orders) AS o),
             totals AS (SELECT order_id, sum(amount) AS amount FROM recent GROUP BY order_id)
        SELECT t.order_id, t.amount FROM totals AS t JOIN recent r ON t.order_id = r.order_id
        WHERE t.order_id IN (SELECT order_id FROM recent)
        """,
    )

    result = nsx(project, "validate", "--json")

    assert result.exit_code == 0, result.output


def test_a_real_table_name_fails_with_a_fix_naming_its_logical_name(project: Path):
    platform = project / "nimblestax.platform.yaml"
    platform.write_text(
        platform.read_text().replace(
            "environments:\n", "environments:\n  prod:\n    host: https://prod.example.com\n"
        )
    )
    write_model(project, "SELECT *\nFROM prod_shop.silver.orders")

    [failure] = failures(project)

    assert failure["rule"] == "NSX205"
    assert failure["name"] == "real-table-name"
    assert failure["line"] == 2
    assert "prod_shop.silver.orders" in failure["message"]
    assert "shop.silver.orders" in failure["fix"]


NOT_QUERIES = [
    ("DROP", "DROP TABLE shop.silver.orders"),
    ("INSERT", "INSERT INTO sales.gold.dim_date SELECT * FROM shop.silver.orders"),
    ("DELETE", "DELETE FROM shop.silver.orders WHERE amount < 0"),
    ("UPDATE", "UPDATE shop.silver.orders SET amount = 0"),
    (
        "MERGE",
        "MERGE INTO shop.silver.orders AS t USING shop.bronze.orders AS s"
        " ON t.order_id = s.order_id WHEN MATCHED THEN DELETE",
    ),
    ("CREATE", "CREATE TABLE sales.gold.copy AS SELECT * FROM shop.silver.orders"),
    ("CREATE", "CREATE VIEW sales.gold.copy AS SELECT * FROM shop.silver.orders"),
    ("USE", "USE CATALOG prod_sales"),
]


@pytest.mark.parametrize(("statement", "query"), NOT_QUERIES)
def test_a_statement_that_is_not_a_query_cannot_be_parsed_as_reads(statement: str, query: str):
    with pytest.raises(sql.Unparseable, match=f"It's a {statement} statement, not a query."):
        sql.parse(query)


@pytest.mark.parametrize("query", [query for _, query in NOT_QUERIES])
def test_a_statement_that_is_not_a_query_fails_with_only_nsx203(project: Path, query: str):
    write_model(project, query)

    [failure] = failures(project)

    assert failure["rule"] == "NSX203"
    assert failure["fix"] == "Make the file one Databricks SQL query that runs on its own."


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM shop.silver.orders",
        "WITH o AS (SELECT * FROM shop.silver.orders) SELECT * FROM o",
        "SELECT order_id FROM shop.silver.orders\n"
        "UNION ALL SELECT order_id FROM sales.gold.dim_date",
        "(SELECT 1 AS a UNION SELECT 2) EXCEPT SELECT 3",
        "VALUES (1, 'a'), (2, 'b')",
        "SELECT * FROM shop.silver.orders;",
    ],
)
def test_every_kind_of_query_validates(project: Path, query: str):
    write_model(project, query)

    result = nsx(project, "validate", "--json")

    assert result.exit_code == 0, result.output


JOINED = "FROM shop.silver.orders o\nJOIN sales.gold.dim_date c USING (order_id)"


@pytest.mark.parametrize(
    "hint",
    [
        "/*+ BROADCAST(c) */",
        "/*+ MERGE(o, c) */",
        "/*+ SHUFFLE_HASH(c) */",
        "/*+ BROADCASTJOIN(c) */",
        "/*+ MAPJOIN(c) */",
        "/*+ BROADCAST(nope) */",
        "/*+ REPARTITION(4) */",
        "/*+ COALESCE(1) */",
    ],
)
def test_a_hint_is_never_a_read_and_compiles_unchanged(project: Path, hint: str):
    query = f"SELECT {hint} o.order_id\n{JOINED}"
    write_model(project, query)

    assert sql.reads(query) == {ORDERS, ("sales", "gold", "dim_date")}
    assert nsx(project, "validate", "--json").exit_code == 0
    compiled = nsx(project, "compile", "--env", "dev")
    assert compiled.exit_code == 0, compiled.output
    assert hint in compiled.stdout


def test_a_hint_naming_a_cte_validates(project: Path):
    write_model(
        project,
        "WITH recent AS (SELECT * FROM shop.silver.orders)\n"
        "SELECT /*+ BROADCAST(recent) */ * FROM sales.gold.dim_date JOIN recent USING (order_id)",
    )

    assert nsx(project, "validate", "--json").exit_code == 0


def test_a_logical_name_in_a_hint_compiles_like_the_join_it_names(project: Path):
    write_model(
        project,
        "SELECT /*+ BROADCAST(shop.bronze.orders) */ o.order_id -- shop.bronze.orders\n"
        "FROM shop.silver.orders o JOIN shop.bronze.orders USING (order_id)\n"
        "WHERE o.note <> 'shop.bronze.orders'",
    )

    result = nsx(project, "compile", "--env", "dev")

    assert result.exit_code == 0, result.output
    assert "/*+ BROADCAST(dev_shop.bronze.orders) */" in result.stdout
    assert "JOIN dev_shop.bronze.orders USING" in result.stdout
    assert "-- shop.bronze.orders" in result.stdout
    assert "'shop.bronze.orders'" in result.stdout


def test_a_hint_does_not_hide_a_bad_read(project: Path):
    write_model(project, "SELECT /*+ BROADCAST(o) */ *\nFROM shop.silver.ordrs o")

    [failure] = failures(project)

    assert failure["rule"] == "NSX201"
    assert failure["message"] == "`shop.silver` has no table `ordrs`."


def test_broken_hint_syntax_is_ignored_like_any_hint(project: Path):
    write_model(project, f"SELECT /*+ BROADCAST(c */ o.order_id\n{JOINED}")

    result = nsx(project, "validate", "--json")

    assert result.exit_code == 0, result.output


def add_environment(project: Path, env: str) -> None:
    platform = project / "nimblestax.platform.yaml"
    platform.write_text(
        platform.read_text().replace(
            "environments:\n", f"environments:\n  {env}:\n    host: https://{env}.example.com\n"
        )
    )


def compiles_in_every_environment(project: Path) -> list[str]:
    outputs = []
    for env in ("dev", "prod"):
        result = nsx(project, "compile", "--env", env)
        assert result.exit_code == 0, result.output
        outputs.append(result.stdout)
    assert nsx(project, "compile").exit_code == 0
    return outputs


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM Shop.Silver.Orders",
        "SELECT * FROM shop.silver.Orders",
        "SELECT * FROM STREAM(Shop.Silver.Orders)",
        "WITH Paid AS (SELECT * FROM shop.silver.orders) SELECT * FROM paid",
    ],
)
def test_names_match_whatever_their_case(project: Path, query: str):
    add_environment(project, "prod")
    write_model(project, query)

    assert sql.reads(query) == {ORDERS}
    assert nsx(project, "validate", "--json").exit_code == 0
    dev, prod = compiles_in_every_environment(project)
    assert "dev_shop.silver.orders" in dev
    assert "prod_shop.silver.orders" in prod


def test_a_source_file_with_capitals_is_read_in_lowercase(project: Path):
    add_environment(project, "prod")
    sources = project / "systems/shop/sources"
    (sources / "orders.yaml").rename(sources / "Orders.yaml")

    assert nsx(project, "validate", "--json").exit_code == 0, failures(project)
    compiles_in_every_environment(project)


def test_a_source_system_and_a_domain_with_capitals_are_read_in_lowercase(project: Path):
    add_environment(project, "prod")
    platform = project / "nimblestax.platform.yaml"
    platform.write_text(
        platform.read_text()
        .replace("  - shop\n", "  - Shop\n")
        .replace("  - sales\n", "  - Sales\n")
    )
    (project / "systems/shop").rename(project / "systems/Shop")
    (project / "domains/sales").rename(project / "domains/Sales")

    assert nsx(project, "validate", "--json").exit_code == 0, failures(project)
    dev, prod = compiles_in_every_environment(project)
    assert "dev_Shop.silver.orders" in dev
    assert "prod_Shop.silver.orders" in prod
    assert "dev_Sales.gold.fct_orders" in dev
    bundle = (project / "build/databricks.yaml").read_text()
    declared = set(yaml.safe_load(bundle)["variables"])
    assert set(re.findall(r"\$\{var\.(\w+)\}", bundle)) <= declared


def test_a_real_table_name_in_capitals_points_to_its_logical_name(project: Path):
    add_environment(project, "prod")
    write_model(project, "SELECT * FROM PROD_SHOP.silver.orders")

    [failure] = failures(project)

    assert failure["rule"] == "NSX205"
    assert "PROD_SHOP.silver.orders is a real table name" in failure["message"]
    assert "shop.silver.orders" in failure["fix"]


def test_a_typo_in_capitals_is_still_unresolved(project: Path):
    write_model(project, "SELECT * FROM Shop.Silver.Ordrs")

    [failure] = failures(project)

    assert failure["rule"] == "NSX201"
    assert failure["message"] == "`shop.silver` has no table `ordrs`."
    assert (
        failure["fix"]
        == "Add a Source in `systems/shop/sources/` called `ordrs`, or correct the name."
    )


def test_a_cte_body_reading_its_own_name_in_another_case_is_unresolved(project: Path):
    write_model(project, "WITH Orders AS (\nSELECT * FROM orders)\nSELECT * FROM ORDERS")

    [failure] = failures(project)

    assert failure["rule"] == "NSX201"
    assert failure["line"] == 2


def test_one_table_in_two_cases_is_one_read_and_one_typo_is_reported_once(project: Path):
    query = "SELECT * FROM shop.silver.orders JOIN SHOP.SILVER.ORDERS USING (order_id)"
    assert sql.reads(query) == {ORDERS}

    write_model(project, "SELECT * FROM shop.silver.ordrs JOIN Shop.Silver.ORDRS USING (id)")
    [failure] = failures(project)
    assert failure["rule"] == "NSX201"


# Each style's billing silver and finance gold schemas, as real names and as written in a
# Logical Name.
NAMING_STYLES = {
    "layer-catalogs": (
        "{env}_silver.billing",
        "{env}_gold.finance",
        "silver.billing",
        "gold.finance",
    ),
    "environment-catalogs": (
        "{env}.billing_silver",
        "{env}.finance_gold",
        "billing_silver",
        "finance_gold",
    ),
}


@pytest.fixture(params=NAMING_STYLES, ids=list(NAMING_STYLES))
def finance(tmp_path: Path, request) -> tuple[Path, str, str, str, str]:
    """A `billing` Source System holding the Source `invoices`, and a `finance` Domain holding
    the Model `fct_invoices`."""
    project = tmp_path
    init = runner.invoke(app, ["init", str(project), "--naming-style", request.param])
    assert init.exit_code == 0, init.output
    silver, gold, logical_silver, logical_gold = NAMING_STYLES[request.param]
    add_environment(project, "prod")
    platform = project / "nimblestax.platform.yaml"
    text = platform.read_text()
    platform.write_text(
        text.replace("  - shop\n", "  - shop\n  - billing\n").replace(
            "  - sales\n", "  - sales\n  - finance\n"
        )
    )
    (project / "systems/billing/sources").mkdir(parents=True)
    (project / "systems/billing/sources/invoices.yaml").write_text(
        "kind: source\nversion: 1\npath: /Volumes/{env}/landing/invoices\nformat: json\n"
    )
    folder = project / "domains/finance"
    (folder / "models/gold").mkdir(parents=True)
    (folder / "models/gold/fct_invoices.yaml").write_text(
        "kind: model\nversion: 1\nsql: fct_invoices.sql\nowner: finance-analytics\n"
    )
    (folder / "models/gold/fct_invoices.sql").write_text(f"SELECT * FROM {logical_silver}.invoices")
    return project, silver, gold, logical_silver, logical_gold


@pytest.mark.parametrize("env", ["dev", "prod"])
@pytest.mark.parametrize(("layer", "entity"), [("silver", "invoices"), ("gold", "fct_invoices")])
def test_a_real_name_of_a_table_in_the_project_points_to_its_logical_name_in_the_style(
    finance: tuple[Path, str, str, str, str], env: str, layer: str, entity: str
):
    project, silver, gold, logical_silver, logical_gold = finance
    real = f"{(silver if layer == 'silver' else gold).format(env=env)}.{entity}"
    logical = f"{logical_silver if layer == 'silver' else logical_gold}.{entity}"
    write_model(project, f"SELECT * FROM {real}")

    [failure] = failures(project)

    assert failure["rule"] == "NSX205"
    assert f"Use its Logical Name, {logical}," in failure["fix"]


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_a_real_name_of_a_table_not_in_the_project_does_not_suggest_it(
    finance: tuple[Path, str, str, str, str], env: str
):
    project, silver, _, logical_silver, _ = finance
    real = f"{silver.format(env=env)}.nope"
    write_model(project, f"SELECT * FROM {real}")

    [failure] = failures(project)

    assert failure["rule"] == "NSX205"
    assert failure["message"] == (
        f"{real} is a real table name, and no table called {logical_silver}.nope is in this"
        " project."
    )
    assert failure["fix"] == (
        f"Declare a Source, Seed or Gold Model called {logical_silver}.nope, or correct the name."
    )


FILE_READS = [
    (
        "read_files",
        "SELECT * FROM read_files('/Volumes/prod_shop/bronze/landing/orders', format => 'json')",
    ),
    ("READ_FILES", "SELECT * FROM READ_FILES('/Volumes/prod_shop/bronze/landing/orders')"),
    ("read_files", "SELECT * FROM STREAM read_files('/Volumes/x', format => 'json')"),
    ("cloud_files", "SELECT * FROM cloud_files('/path', 'json')"),
    ("read_kafka", "SELECT * FROM read_kafka(bootstrapServers => 'x', subscribe => 'orders')"),
    ("sales.gold.my_tvf", "SELECT * FROM sales.gold.my_tvf(1)"),
    ("sales.gold.range", "SELECT * FROM sales.gold.range(10)"),
    (
        "parquet.`/Volumes/prod_shop/bronze/landing/orders`",
        "SELECT * FROM parquet.`/Volumes/prod_shop/bronze/landing/orders`",
    ),
    ("JSON.`/tmp/x`", "SELECT * FROM JSON.`/tmp/x`"),
]


@pytest.mark.parametrize(("function", "query"), FILE_READS)
def test_a_gold_model_cannot_read_files_or_external_data(project: Path, function: str, query: str):
    assert sql.parse(query).file_reads == [sql.Found(function, 1)]
    write_model(project, query)

    [failure] = failures(project)

    assert failure["rule"] == "NSX206"
    assert failure["name"] == "file-read"
    assert failure["message"] == (
        f"{function} reads data that isn't a table in this project,"
        " so Nimblestax can't check it or point it at each Environment."
    )
    assert failure["fix"] == (
        "A Gold Model reads tables. Declare a Source for these files"
        " and read its silver table by Logical Name."
    )


def test_a_file_read_joined_to_a_good_read_is_the_only_problem(project: Path):
    query = (
        "SELECT * FROM shop.silver.orders o\n"
        "JOIN read_files('/Volumes/x', format => 'json') f ON o.order_id = f.order_id"
    )
    write_model(project, query)

    [failure] = failures(project)

    assert failure["rule"] == "NSX206"
    assert failure["line"] == 2
    assert sql.reads(query) == {ORDERS}


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM range(10)",
        "SELECT * FROM RANGE(1, 10, 2) AS r",
        "SELECT * FROM explode(array(1, 2, 3))",
        "SELECT * FROM explode_outer(array(1))",
        "SELECT * FROM posexplode(array(1))",
        "SELECT * FROM posexplode_outer(array(1))",
        "SELECT * FROM inline(array(struct(1, 'a')))",
        "SELECT * FROM inline_outer(array(struct(1, 'a')))",
        "SELECT * FROM stack(2, 1, 'a', 2, 'b')",
        "SELECT * FROM json_tuple('{\"a\": 1}', 'a')",
        "SELECT * FROM VALUES (1, 'a'), (2, 'b') AS t(id, code)",
        "SELECT o.order_id, item\nFROM shop.silver.orders o\n"
        "LATERAL VIEW explode(o.items) t AS item",
        "SELECT explode(sequence(DATE'2020-01-01', DATE'2020-12-31', INTERVAL 1 DAY)) AS d",
    ],
)
def test_a_function_that_reads_nothing_is_allowed_and_compiles_unchanged(project: Path, query: str):
    write_model(project, query)

    assert nsx(project, "validate", "--json").exit_code == 0, failures(project)
    compiled = nsx(project, "compile", "--env", "dev")
    assert compiled.exit_code == 0, compiled.output
    assert query.replace("shop.silver.orders", "dev_shop.silver.orders") in compiled.stdout
