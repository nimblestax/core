"""A read that names no table says which part of its Logical Name names nothing in the project."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nimblestax.cli import app

runner = CliRunner()
STARTER_SQL = "domains/sales/models/gold/fct_orders.sql"


def init(project: Path, style: str, domains: tuple[str, ...] = ()) -> Path:
    result = runner.invoke(app, ["init", str(project), "--naming-style", style])
    assert result.exit_code == 0, result.output
    platform = project / "nimblestax.platform.yaml"
    platform.write_text(platform.read_text() + "".join(f"  - {d}\n" for d in domains))
    return project


def failure_reading(project: Path, written: str) -> dict:
    (project / STARTER_SQL).write_text(f"SELECT *\nFROM {written}\n")
    result = runner.invoke(app, ["validate", "--json", "--project", str(project)])
    assert result.exit_code == 1, result.output
    [failure] = json.loads(result.stdout)["diagnostics"]
    assert failure["rule"] == "NSX201"
    assert failure["line"] == 2
    return failure


@pytest.mark.parametrize(
    ("style", "written"),
    [
        ("layer-catalogs", "gold.marketing.fct_leads"),
        ("system-and-domain-catalogs", "marketing.gold.fct_leads"),
    ],
)
def test_an_unknown_domain_is_named_with_the_projects_domains(
    tmp_path: Path, style: str, written: str
):
    project = init(tmp_path, style, domains=("finance", "shared"))

    failure = failure_reading(project, written)

    assert failure["message"] == (
        "`marketing` isn't a Domain in this project. Its Domains are sales, finance and shared."
    )
    assert failure["fix"] == (
        "Correct the Domain, or add it to `domains:` in the Platform Contract."
    )


@pytest.mark.parametrize(
    ("style", "written"),
    [
        ("layer-catalogs", "platinum.sales.fct_orders"),
        ("system-and-domain-catalogs", "sales.platinum.fct_orders"),
    ],
)
def test_an_unknown_layer_is_named_with_the_projects_layers(
    tmp_path: Path, style: str, written: str
):
    project = init(tmp_path, style)

    failure = failure_reading(project, written)

    assert failure["message"] == (
        "`platinum` isn't a Layer in this project. Its Layers are bronze, silver and gold."
    )
    assert failure["fix"] == (
        "Correct the Layer, or add it to `naming.layers.models` in the Platform Contract."
    )


@pytest.mark.parametrize(
    ("style", "prefix"),
    [
        ("layer-catalogs", "gold.sales"),
        ("system-and-domain-catalogs", "sales.gold"),
        ("environment-catalogs", "sales_gold"),
    ],
)
def test_an_unknown_table_in_a_known_domain_and_layer_suggests_the_closest_one(
    tmp_path: Path, style: str, prefix: str
):
    project = init(tmp_path, style)

    failure = failure_reading(project, f"{prefix}.dim_dates")

    assert failure["message"] == f"`{prefix}` has no table `dim_dates`."
    assert failure["fix"] == f"Correct it to {prefix}.dim_date, the closest table there."


@pytest.mark.parametrize(
    ("written", "fix"),
    [
        (
            "silver.sales.customers",
            "Add a Source in `domains/sales/sources/` or a Seed in `domains/sales/seeds/` called"
            " `customers`, or correct the name.",
        ),
        (
            "bronze.sales.customers",
            "Add a Source in `domains/sales/sources/` called `customers`, or correct the name.",
        ),
        (
            "gold.sales.customers",
            "Add a Gold Model in `domains/sales/models/gold/` called `customers`, or correct the"
            " name.",
        ),
    ],
)
def test_an_unknown_table_with_none_close_says_where_to_add_it(
    tmp_path: Path, written: str, fix: str
):
    project = init(tmp_path, "layer-catalogs")

    failure = failure_reading(project, written)

    prefix, entity = written.rsplit(".", 1)
    assert failure["message"] == f"`{prefix}` has no table `{entity}`."
    assert failure["fix"] == fix


def test_a_name_whose_layer_and_domain_are_both_unknown_names_both(tmp_path: Path):
    project = init(tmp_path, "layer-catalogs")

    failure = failure_reading(project, "platinum.marketing.fct_leads")

    assert failure["message"] == (
        "`platinum` isn't a Layer in this project. Its Layers are bronze, silver and gold."
        " `marketing` isn't a Domain in this project. Its only Domain is sales."
    )
    assert failure["fix"] == (
        "Correct the Layer, or add it to `naming.layers.models` in the Platform Contract."
        " Correct the Domain, or add it to `domains:` in the Platform Contract."
    )


def test_under_environment_catalogs_an_unknown_prefix_lists_the_valid_ones(tmp_path: Path):
    project = init(tmp_path, "environment-catalogs")

    failure = failure_reading(project, "marketing_gold.fct_leads")

    assert failure["message"] == (
        "`marketing_gold` isn't a Domain and Layer in this project. Its Domains and Layers are"
        " written sales_bronze, sales_silver and sales_gold."
    )
    assert failure["fix"] == (
        "Correct the name to one of these, or add its Domain to `domains:` or its Layer to"
        " `naming.layers.models` in the Platform Contract."
    )


def test_a_project_with_one_domain_names_it_as_its_only_domain(tmp_path: Path):
    project = init(tmp_path, "layer-catalogs")

    failure = failure_reading(project, "gold.marketing.fct_leads")

    assert failure["message"] == (
        "`marketing` isn't a Domain in this project. Its only Domain is sales."
    )
