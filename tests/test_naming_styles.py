"""`nsx init` offers three Naming Styles and writes the one chosen into the contract."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nimblestax import cli
from nimblestax.cli import app

PLATFORM = "nimblestax.platform.yaml"

runner = CliRunner()


def nsx(project: Path, *args: str, input: str | None = None):
    return runner.invoke(app, [*args, "--project", str(project)], input=input)


def init(project: Path, *args: str, input: str | None = None):
    return runner.invoke(app, ["init", str(project), *args], input=input)


def add_environment(project: Path, env: str) -> None:
    contract = project / PLATFORM
    config = yaml.safe_load(contract.read_text())
    config["environments"][env] = {"host": "https://prod.cloud.databricks.com"}
    contract.write_text(yaml.safe_dump(config, sort_keys=False))


def test_layer_catalogs_writes_its_style_and_resolves_a_logical_name(tmp_path: Path):
    result = init(tmp_path, "--naming-style", "layer-catalogs", "--json")
    assert result.exit_code == 0, result.output

    assert naming(tmp_path) == "layer-catalogs"
    add_environment(tmp_path, "prod")
    compiled = nsx(tmp_path, "compile", "--env", "prod")
    assert compiled.exit_code == 0, compiled.output
    assert "STREAMING TABLE prod_silver.shop.orders" in compiled.stdout


STYLES = [
    ("system-and-domain-catalogs", "prod_shop.silver.orders"),
    ("layer-catalogs", "prod_silver.shop.orders"),
    ("environment-catalogs", "prod.shop_silver.orders"),
]
PATHS = {
    "system-and-domain-catalogs": "/Volumes/{env}_shop/bronze/landing/orders",
    "layer-catalogs": "/Volumes/{env}_bronze/shop/landing/orders",
    "environment-catalogs": "/Volumes/{env}/shop_bronze/landing/orders",
}


@pytest.mark.parametrize(("style", "silver"), STYLES)
def test_each_style_writes_only_its_name_and_compiles(tmp_path: Path, style: str, silver: str):
    assert init(tmp_path, "--naming-style", style).exit_code == 0

    contract = yaml.safe_load((tmp_path / PLATFORM).read_text())
    assert set(contract) == {
        "kind",
        "version",
        "name",
        "environments",
        "naming",
        "systems",
        "domains",
    }
    assert contract["naming"] == {"style": style, "layers": {"models": ["gold"]}}
    assert nsx(tmp_path, "validate").exit_code == 0
    add_environment(tmp_path, "prod")
    compiled = nsx(tmp_path, "compile", "--env", "prod").stdout
    assert f"STREAMING TABLE {silver}" in compiled
    assert f"FROM {silver}" in compiled  # fct_orders reads `shop.silver.orders`.


@pytest.mark.parametrize("style", PATHS)
def test_the_starter_source_path_follows_the_style(tmp_path: Path, style: str):
    init(tmp_path, "--naming-style", style)

    source = yaml.safe_load((tmp_path / "systems/shop/sources/orders.yaml").read_text())
    assert source["path"] == PATHS[style]


def test_the_starter_gold_models_sit_in_their_layer_folder(tmp_path: Path):
    init(tmp_path)

    models = tmp_path / "domains/sales/models"
    assert sorted(p.name for p in models.iterdir()) == ["gold"]
    assert {p.stem for p in (models / "gold").glob("*.yaml")} == {"dim_date", "fct_orders"}
    compiled = nsx(tmp_path, "compile", "--env", "dev")
    assert compiled.exit_code == 0, compiled.output
    assert "MATERIALIZED VIEW dev_sales.gold.fct_orders" in compiled.stdout
    assert "MATERIALIZED VIEW dev_sales.gold.dim_date" in compiled.stdout


@pytest.mark.parametrize(
    ("style", "catalogs", "schemas"),
    [
        (
            "system-and-domain-catalogs",
            ["dev_shop", "dev_sales"],
            ["dev_shop.bronze", "dev_shop.silver", "dev_sales.gold"],
        ),
        (
            "layer-catalogs",
            ["dev_bronze", "dev_silver", "dev_gold"],
            ["dev_bronze.shop", "dev_silver.shop", "dev_gold.sales"],
        ),
        (
            "environment-catalogs",
            ["dev"],
            ["dev.shop_bronze", "dev.shop_silver", "dev.sales_gold"],
        ),
    ],
)
def test_init_lists_the_exact_catalogs_and_schemas_to_create(
    tmp_path: Path, style: str, catalogs: list[str], schemas: list[str]
):
    result = init(tmp_path, "--naming-style", style, "--json")

    created = json.loads(result.stdout)["result"]
    assert created["naming_style"] == style
    assert created["catalogs"] == catalogs
    assert created["schemas"] == schemas


def test_init_tells_a_person_what_to_create_and_that_any_style_fits_one_workspace(
    tmp_path: Path,
):
    result = init(tmp_path, "--naming-style", "layer-catalogs")

    assert result.exit_code == 0, result.output
    for name in ("dev_silver", "dev_silver.shop", "dev_bronze.shop", "dev_gold.sales"):
        assert name in result.stdout
    assert "one workspace for all Environments" in result.stdout


def naming(project: Path) -> str:
    return yaml.safe_load((project / PLATFORM).read_text())["naming"]["style"]


def test_at_a_terminal_pressing_enter_takes_system_and_domain_catalogs(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli, "_at_a_terminal", lambda: True)

    result = init(tmp_path, input="\n")

    assert result.exit_code == 0, result.output
    assert naming(tmp_path) == "system-and-domain-catalogs"
    for style in ("system-and-domain-catalogs", "layer-catalogs", "environment-catalogs"):
        assert style in result.output
    assert "prod_silver.salesforce.accounts" in result.output
    assert result.output.count("one workspace for all Environments") == 2  # Prompt and output.


def test_at_a_terminal_another_style_can_be_chosen(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli, "_at_a_terminal", lambda: True)

    result = init(tmp_path, input="environment-catalogs\n")

    assert result.exit_code == 0, result.output
    assert naming(tmp_path) == "environment-catalogs"


def test_with_the_flag_init_asks_nothing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli, "_at_a_terminal", lambda: True)

    result = init(tmp_path, "--naming-style", "layer-catalogs")

    assert result.exit_code == 0, result.output
    assert "Naming Style [" not in result.output
    assert naming(tmp_path) == "layer-catalogs"


def test_away_from_a_terminal_init_asks_nothing_and_takes_system_and_domain_catalogs(
    tmp_path: Path,
):
    result = init(tmp_path)

    assert result.exit_code == 0, result.output
    assert "Naming Style [" not in result.output
    assert naming(tmp_path) == "system-and-domain-catalogs"
