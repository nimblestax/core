"""Source Layers are always bronze and silver. A project names its model Layers, in no order."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nimblestax.cli import app

PLATFORM = "nimblestax.platform.yaml"

runner = CliRunner()


def nsx(project: Path, *args: str):
    return runner.invoke(app, [*args, "--project", str(project)])


@pytest.fixture
def project(tmp_path: Path) -> Path:
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    return tmp_path


def set_model_layers(project: Path, *layers: str) -> None:
    platform = project / PLATFORM
    listed = ", ".join(layers)
    platform.write_text(platform.read_text().replace("models: [gold]", f"models: [{listed}]"))


def write_model(project: Path, path: str, query: str) -> None:
    config = project / "domains" / path
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"kind: model\nversion: 1\nsql: {config.stem}.sql\nowner: sales-analytics\n")
    config.with_suffix(".sql").write_text(query)


def diagnostics(project: Path) -> list[dict]:
    result = nsx(project, "validate", "--json")
    assert result.exit_code == 1, result.output
    return json.loads(result.stdout)["diagnostics"]


def passes(project: Path) -> None:
    result = nsx(project, "validate", "--json")
    assert result.exit_code == 0, result.output


def test_a_model_in_a_second_layer_resolves_and_reads_gold(project: Path):
    set_model_layers(project, "gold", "marts")
    write_model(project, "sales/models/marts/x.yaml", "SELECT * FROM sales.gold.dim_date")
    write_model(project, "sales/models/gold/y.yaml", "SELECT * FROM sales.marts.x")

    passes(project)
    compiled = nsx(project, "compile", "--env", "dev")
    assert compiled.exit_code == 0, compiled.output
    assert "MATERIALIZED VIEW dev_sales.marts.x" in compiled.stdout


def test_a_loop_across_model_layers_fails_with_nsx208(project: Path):
    set_model_layers(project, "gold", "marts")
    write_model(project, "sales/models/gold/a.yaml", "SELECT * FROM sales.marts.b")
    write_model(project, "sales/models/marts/b.yaml", "SELECT * FROM sales.gold.a")

    [failure] = diagnostics(project)

    assert failure["rule"] == "NSX208"
    assert "sales.gold.a → sales.marts.b → sales.gold.a" in failure["message"]


def test_a_contract_that_lists_source_layers_fails_naming_the_field(project: Path):
    path = project / PLATFORM
    path.write_text(
        path.read_text().replace("  layers:\n", "  layers:\n    sources: [bronze, silver]\n")
    )

    [failure] = diagnostics(project)

    assert failure["rule"] == "NSX106"
    assert failure["message"].startswith("naming.layers.sources: ")


def test_init_no_longer_writes_source_layers(project: Path):
    assert "sources:" not in (project / PLATFORM).read_text()
    passes(project)


@pytest.mark.parametrize("layer", ["silver", "Bronze"])
def test_a_model_layer_named_like_a_source_layer_fails(project: Path, layer: str):
    set_model_layers(project, "gold", layer)

    [failure] = diagnostics(project)

    assert failure["rule"] == "NSX126"
    assert failure["name"] == "model-layer-named-like-a-source-layer"
    assert failure["file"] == PLATFORM
    assert layer in failure["message"]


def add_domain(project: Path, domain: str) -> None:
    platform = project / PLATFORM
    platform.write_text(platform.read_text().replace("  - sales\n", f"  - sales\n  - {domain}\n"))


@pytest.mark.parametrize(
    ("domain", "layer"), [("gold", "gold"), ("silver", "silver"), ("Bronze", "bronze")]
)
def test_a_domain_named_like_a_layer_fails_naming_both(project: Path, domain: str, layer: str):
    add_domain(project, domain)

    [failure] = diagnostics(project)

    assert failure["rule"] == "NSX134"
    assert failure["name"] == "domain-named-like-a-layer"
    assert failure["file"] == PLATFORM
    assert f"`{domain}` is the {layer} Layer, so it can't also be a Domain" in failure["message"]
    assert "Rename the Domain" in failure["fix"]
    # Source Layers are fixed, so only a model Layer can be renamed instead.
    assert ("naming.layers.models" in failure["fix"]) == (layer not in {"bronze", "silver"})


def test_every_domain_named_like_a_layer_is_named_at_once(project: Path):
    add_domain(project, "gold")
    add_domain(project, "silver")

    [failure] = diagnostics(project)

    assert failure["rule"] == "NSX134"
    # In the order `domains` lists them: `add_domain` puts each one straight after `sales`.
    assert "`silver` and `gold` are Layers, so they can't also be Domains" in failure["message"]
    assert "Rename each of these Domains" in failure["fix"]


def test_a_model_layer_named_like_a_domain_can_be_fixed_by_renaming_either(project: Path):
    set_model_layers(project, "gold", "sales")

    [failure] = diagnostics(project)

    assert failure["rule"] == "NSX134"
    assert "`sales` is the sales Layer, so it can't also be a Domain" in failure["message"]
    assert "Rename the Domain" in failure["fix"]
    assert "or rename the model Layer in `naming.layers.models`" in failure["fix"]


@pytest.mark.parametrize("path", ["sales/models/x.yaml", "sales/models/serving/x.yaml"])
def test_a_model_outside_a_model_layer_folder_fails_listing_the_layers(project: Path, path: str):
    set_model_layers(project, "gold", "marts")
    write_model(project, path, "SELECT * FROM sales.gold.dim_date")

    [failure] = diagnostics(project)

    assert failure["rule"] == "NSX127"
    assert failure["name"] == "model-outside-a-layer"
    assert failure["file"] == f"domains/{path}"
    assert "gold" in failure["fix"] and "marts" in failure["fix"]


def test_deeper_folders_are_read_and_change_nothing_about_the_table(project: Path):
    shop = project / "systems/shop"
    (shop / "sources/erp/eu").mkdir(parents=True)
    (shop / "sources/orders.yaml").rename(shop / "sources/erp/eu/orders.yaml")
    sales = project / "domains/sales"
    (sales / "seeds/reference").mkdir(parents=True)
    (sales / "seeds/reference/countries.yaml").write_text(
        "kind: seed\nversion: 1\nfile: countries.csv\ncolumns:\n  code: STRING\n"
    )
    (sales / "seeds/reference/countries.csv").write_text("code\nAU\n")
    write_model(
        project, "sales/models/gold/finance/monthly/x.yaml", "SELECT * FROM sales.gold.countries"
    )

    compiled = nsx(project, "compile", "--env", "dev")

    assert compiled.exit_code == 0, compiled.output
    assert "STREAMING TABLE dev_shop.silver.orders" in compiled.stdout
    assert "dev_sales.gold.countries" in compiled.stdout
    assert "MATERIALIZED VIEW dev_sales.gold.x" in compiled.stdout


# Sources are in a Source System's folder, and Seeds and Gold Models in a Domain's.
SAME_NAME = {
    "sources": ("systems/shop", "sources/a/orders.yaml", "sources/b/orders.yaml"),
    "seeds": ("domains/sales", "seeds/a/countries.yaml", "seeds/countries.yaml"),
    "models": ("domains/sales", "models/gold/a/x.yaml", "models/gold/b/x.yaml"),
}


@pytest.mark.parametrize("kind", SAME_NAME)
def test_two_files_with_one_name_in_one_folders_layer_fail_naming_both(project: Path, kind: str):
    home, first, second = SAME_NAME[kind]
    folder = project / home
    starter_source = project / "systems/shop/sources/orders.yaml"
    for path in (first, second):
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        if kind == "models":
            write_model(project, f"sales/{path}", "SELECT * FROM shop.silver.orders")
        elif kind == "seeds":
            (folder / path).write_text(
                "kind: seed\nversion: 1\nfile: countries.csv\ncolumns:\n  code: STRING\n"
            )
            (folder / path).with_suffix(".csv").write_text("code\nAU\n")
        else:
            (folder / path).write_text(starter_source.read_text())
    starter_source.unlink()

    [failure] = [d for d in diagnostics(project) if d["rule"] == "NSX120"]

    assert f"{home}/{first}" in failure["message"]
    assert f"{home}/{second}" in failure["message"]
    assert nsx(project, "compile").exit_code == 1


def test_one_name_in_two_model_layers_is_two_tables(project: Path):
    set_model_layers(project, "gold", "marts")
    write_model(project, "sales/models/gold/x.yaml", "SELECT * FROM shop.silver.orders")
    write_model(project, "sales/models/marts/x.yaml", "SELECT * FROM sales.gold.x")

    passes(project)


def bundle(project: Path) -> dict:
    result = nsx(project, "compile")
    assert result.exit_code == 0, result.output
    return yaml.safe_load((project / "build/databricks.yaml").read_text())


def test_a_model_layer_adds_a_schema_not_a_pipeline(project: Path):
    set_model_layers(project, "gold", "marts")
    write_model(project, "sales/models/marts/x.yaml", "SELECT * FROM sales.gold.dim_date")

    package = bundle(project)

    assert sorted(package["resources"]["pipelines"]) == ["sales_gold", "shop_ingest"]
    assert package["targets"]["dev"]["variables"]["schema_sales_marts"] == "marts"


def test_the_order_of_model_layers_changes_nothing(project: Path):
    write_model(project, "sales/models/marts/x.yaml", "SELECT * FROM sales.gold.dim_date")
    set_model_layers(project, "gold", "marts")
    first = bundle(project)
    (project / PLATFORM).write_text(
        (project / PLATFORM).read_text().replace("[gold, marts]", "[marts, gold]")
    )

    assert bundle(project) == first


def test_a_layer_catalogs_project_with_a_second_source_system_validates_and_compiles(
    tmp_path: Path,
):
    assert (
        runner.invoke(app, ["init", str(tmp_path), "--naming-style", "layer-catalogs"]).exit_code
        == 0
    )
    platform = tmp_path / PLATFORM
    platform.write_text(platform.read_text().replace("  - shop\n", "  - shop\n  - salesforce\n"))
    sources = tmp_path / "systems/salesforce/sources"
    sources.mkdir(parents=True)
    (sources / "accounts.yaml").write_text(
        "kind: source\nversion: 1\npath: /Volumes/{env}_bronze/salesforce/landing/accounts\n"
        "format: json\n"
    )
    write_model(
        tmp_path, "sales/models/gold/dim_account.yaml", "SELECT * FROM silver.salesforce.accounts"
    )

    passes(tmp_path)
    compiled = nsx(tmp_path, "compile", "--env", "dev")
    assert compiled.exit_code == 0, compiled.output
    assert "STREAMING TABLE dev_silver.salesforce.accounts" in compiled.stdout
    assert "MATERIALIZED VIEW dev_gold.sales.dim_account" in compiled.stdout
    assert "FROM dev_silver.salesforce.accounts" in compiled.stdout
