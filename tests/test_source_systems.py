"""Source Systems hold Sources, and Domains hold Gold Models and Seeds."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nimblestax import names
from nimblestax.cli import app
from nimblestax.deploy import pinned_cli
from nimblestax.load.project import load

runner = CliRunner()

STYLES = ["layer-catalogs", "system-and-domain-catalogs", "environment-catalogs"]

# How a Gold Model writes square's silver orders and the Shared Domain's dim_date, by style.
SQUARE_ORDERS = {
    "layer-catalogs": "silver.square.orders",
    "system-and-domain-catalogs": "square.silver.orders",
    "environment-catalogs": "square_silver.orders",
}
SHOPIFY_CUSTOMERS = {
    "layer-catalogs": "silver.shopify.customers",
    "system-and-domain-catalogs": "shopify.silver.customers",
    "environment-catalogs": "shopify_silver.customers",
}
SHARED_DIM_DATE = {
    "layer-catalogs": "gold.shared.dim_date",
    "system-and-domain-catalogs": "shared.gold.dim_date",
    "environment-catalogs": "shared_gold.dim_date",
}


def nsx(project: Path, *args: str):
    return runner.invoke(app, [*args, "--project", str(project)])


def write(project: Path, path: str, text: str) -> None:
    file = project / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


def source(name: str) -> str:
    return f"kind: source\nversion: 1\npath: /Volumes/landing/{name}\nformat: json\n"


def model(name: str) -> str:
    return f"kind: model\nversion: 1\nsql: {name}.sql\n"


def two_systems_two_domains(
    project: Path, style: str, host: str = "https://dev.cloud.databricks.com"
) -> Path:
    """square and shopify feeding the Shared Domain and sales."""
    write(
        project,
        "nimblestax.platform.yaml",
        "kind: platform\nversion: 1\nname: shop\nenvironments:\n  dev:\n"
        f"    host: {host}\n    role: development\n"
        "  prod:\n    role: production\n"
        f"naming:\n  style: {style}\n  layers:\n    models: [gold]\n"
        "systems:\n  - square\n  - shopify\ndomains:\n  - shared\n  - sales\n",
    )
    write(project, "systems/square/sources/orders.yaml", source("orders"))
    write(project, "systems/shopify/sources/customers.yaml", source("customers"))
    write(project, "domains/shared/models/gold/dim_date.yaml", model("dim_date"))
    write(project, "domains/shared/models/gold/dim_date.sql", "SELECT current_date() AS d\n")
    write(project, "domains/sales/models/gold/fct_orders.yaml", model("fct_orders"))
    write(
        project,
        "domains/sales/models/gold/fct_orders.sql",
        f"SELECT o.*\nFROM {SQUARE_ORDERS[style]} AS o\n"
        f"JOIN {SHOPIFY_CUSTOMERS[style]} AS c ON o.customer_id = c.customer_id\n"
        f"JOIN {SHARED_DIM_DATE[style]} AS d ON o.ordered_at = d.d\n",
    )
    return project


@pytest.mark.parametrize("style", STYLES)
def test_each_source_system_gets_an_ingest_pipeline_and_each_domain_a_gold_pipeline(
    tmp_path: Path, style: str
):
    project = two_systems_two_domains(tmp_path, style)
    validated = nsx(project, "validate")
    assert validated.exit_code == 0, validated.output

    result = nsx(project, "compile")

    assert result.exit_code == 0, result.output
    bundle = yaml.safe_load((project / "build/databricks.yaml").read_text())
    pipelines = bundle["resources"]["pipelines"]
    assert sorted(pipelines) == ["sales_gold", "shared_gold", "shopify_ingest", "square_ingest"]
    tasks = {task["task_key"]: task for task in bundle["resources"]["jobs"]["refresh"]["tasks"]}
    needs = [needed["task_key"] for needed in tasks["sales_gold"]["depends_on"]]
    assert sorted(needs) == ["shared_gold", "shopify_ingest", "square_ingest"]
    assert "depends_on" not in tasks["square_ingest"]


@pytest.mark.parametrize("style", STYLES)
def test_a_domains_gold_model_reads_a_source_systems_silver(tmp_path: Path, style: str):
    project = two_systems_two_domains(tmp_path, style)

    result = nsx(project, "compile", "--env", "prod")

    assert result.exit_code == 0, result.output
    real = {
        "layer-catalogs": "prod_silver.square.orders",
        "system-and-domain-catalogs": "prod_square.silver.orders",
        "environment-catalogs": "prod.square_silver.orders",
    }[style]
    assert f"FROM {real} AS o" in result.stdout


def test_a_source_left_in_a_domain_fails_naming_the_folder_it_moves_to(tmp_path: Path):
    project = two_systems_two_domains(tmp_path, "layer-catalogs")
    write(project, "domains/sales/sources/refunds.yaml", source("refunds"))

    result = nsx(project, "validate", "--json")

    assert result.exit_code == 1, result.output
    [found] = json.loads(result.stdout)["diagnostics"]
    assert found["rule"] == "NSX135"
    assert found["file"] == "domains/sales/sources/refunds.yaml"
    assert "systems/<system>/sources/" in found["fix"]
    assert "`systems`" in found["fix"]


@pytest.mark.parametrize(
    ("style", "schemas"),
    [
        (
            "layer-catalogs",
            [
                "prod_bronze.square",
                "prod_silver.square",
                "prod_bronze.shopify",
                "prod_silver.shopify",
                "prod_gold.shared",
                "prod_gold.sales",
            ],
        ),
        (
            "system-and-domain-catalogs",
            [
                "prod_square.bronze",
                "prod_square.silver",
                "prod_shopify.bronze",
                "prod_shopify.silver",
                "prod_shared.gold",
                "prod_sales.gold",
            ],
        ),
        (
            "environment-catalogs",
            [
                "prod.square_bronze",
                "prod.square_silver",
                "prod.shopify_bronze",
                "prod.shopify_silver",
                "prod.shared_gold",
                "prod.sales_gold",
            ],
        ),
    ],
)
def test_a_source_system_has_only_bronze_and_silver_and_a_domain_only_model_layers(
    tmp_path: Path, style: str, schemas: list[str]
):
    project = load(two_systems_two_domains(tmp_path, style))

    _, needed = names.platform_objects(project.platform, ["prod"])

    assert needed == schemas


def seed(project: Path, path: str, extra: str = "") -> None:
    write(
        project,
        path,
        f"kind: seed\nversion: 1\nfile: regions.csv\ncolumns:\n  code: STRING\n{extra}",
    )
    write(project, str(Path(path).with_name("regions.csv")), "code\nAU\n")


def test_a_seed_lands_in_its_domains_model_layer_in_its_gold_pipeline(tmp_path: Path):
    project = two_systems_two_domains(tmp_path, "layer-catalogs")
    seed(project, "domains/sales/seeds/regions.yaml")
    write(
        project,
        "domains/sales/models/gold/fct_orders.sql",
        "SELECT o.*\nFROM silver.square.orders AS o\n"
        "JOIN gold.sales.regions AS r ON o.r = r.code\n",
    )

    result = nsx(project, "compile", "--env", "prod")

    assert result.exit_code == 0, result.output
    assert "MATERIALIZED VIEW prod_gold.sales.regions" in result.stdout
    assert "JOIN prod_gold.sales.regions AS r" in result.stdout
    assert nsx(project, "compile").exit_code == 0
    assert (project / "build/src/sales/gold/regions.sql").is_file()


def test_a_seed_has_no_export(tmp_path: Path):
    project = two_systems_two_domains(tmp_path, "layer-catalogs")
    seed(project, "domains/sales/seeds/regions.yaml", "export: true\n")

    result = nsx(project, "validate", "--json")

    assert result.exit_code == 1, result.output
    [found] = json.loads(result.stdout)["diagnostics"]
    assert found["rule"] == "NSX106"
    assert "export" in found["message"]


def test_any_domain_reads_any_source_systems_silver_and_never_another_domains_gold(
    tmp_path: Path,
):
    project = two_systems_two_domains(tmp_path, "layer-catalogs")
    write(project, "domains/finance/models/gold/fct_revenue.yaml", model("fct_revenue"))
    write(
        project,
        "domains/finance/models/gold/fct_revenue.sql",
        "SELECT o.amount\nFROM silver.square.orders AS o\n"
        "JOIN gold.sales.fct_orders AS f ON o.order_id = f.order_id\n",
    )
    platform = project / "nimblestax.platform.yaml"
    platform.write_text(platform.read_text().replace("  - sales\n", "  - sales\n  - finance\n"))

    result = nsx(project, "validate", "--json")

    assert result.exit_code == 1, result.output
    [found] = json.loads(result.stdout)["diagnostics"]
    assert found["rule"] == "NSX209"
    assert "gold.sales.fct_orders" in found["message"]
    assert "Shared Domain" in found["fix"]


def test_a_source_has_no_export(tmp_path: Path):
    project = two_systems_two_domains(tmp_path, "layer-catalogs")
    orders = project / "systems/square/sources/orders.yaml"
    orders.write_text(orders.read_text() + "silver:\n  export: true\n")

    result = nsx(project, "validate", "--json")

    assert result.exit_code == 1, result.output
    [found] = json.loads(result.stdout)["diagnostics"]
    assert found["rule"] == "NSX106"
    assert "export" in found["message"]


@pytest.mark.parametrize("style", STYLES)
def test_databricks_accepts_the_bundle_of_two_source_systems_and_two_domains(
    tmp_path: Path, stub_workspace: str, style: str
):
    project = two_systems_two_domains(tmp_path / "shop", style, stub_workspace)
    assert nsx(project, "compile").exit_code == 0

    validated = subprocess.run(
        [pinned_cli.databricks(), "bundle", "validate", "--target", "dev", "--output", "json"],
        cwd=project / "build",
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "DATABRICKS_HOST": stub_workspace,
            "DATABRICKS_TOKEN": "not-a-real-token",
        },
        capture_output=True,
        text=True,
    )

    assert validated.returncode == 0, validated.stderr
    pipelines = json.loads(validated.stdout)["resources"]["pipelines"]
    assert sorted(pipelines) == ["sales_gold", "shared_gold", "shopify_ingest", "square_ingest"]
