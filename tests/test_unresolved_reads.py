"""A read that names no table says which part of its Logical Name names nothing in the project."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nimblestax.cli import app

runner = CliRunner()
STARTER_SQL = "domains/sales/models/gold/fct_orders.sql"


def init(
    project: Path, style: str, domains: tuple[str, ...] = (), systems: tuple[str, ...] = ()
) -> Path:
    result = runner.invoke(app, ["init", str(project), "--naming-style", style])
    assert result.exit_code == 0, result.output
    platform = project / "nimblestax.platform.yaml"
    text = platform.read_text().replace(
        "systems:\n  - shop\n", "systems:\n  - shop\n" + "".join(f"  - {s}\n" for s in systems)
    )
    platform.write_text(text + "".join(f"  - {d}\n" for d in domains))
    return project


def failure_reading(project: Path, written: str, rule: str = "NSX201") -> dict:
    (project / STARTER_SQL).write_text(f"SELECT *\nFROM {written}\n")
    result = runner.invoke(app, ["validate", "--json", "--project", str(project)])
    assert result.exit_code == 1, result.output
    [failure] = json.loads(result.stdout)["diagnostics"]
    assert failure["rule"] == rule
    assert failure["line"] == 2
    return failure


@pytest.mark.parametrize(
    ("style", "written"),
    [
        ("layer-catalogs", "gold.marketing.fct_leads"),
        ("system-and-domain-catalogs", "marketing.gold.fct_leads"),
    ],
)
def test_an_unknown_domain_is_named_with_the_projects_source_systems_and_domains(
    tmp_path: Path, style: str, written: str
):
    project = init(tmp_path, style, domains=("finance", "shared"), systems=("crm",))

    failure = failure_reading(project, written)

    assert failure["message"] == (
        "`marketing` isn't a Source System or Domain in this project. Its Source Systems are"
        " shop and crm, and its Domains are sales, finance and shared."
    )
    assert failure["fix"] == (
        "Correct it, or add it to `systems:` or `domains:` in the Platform Contract."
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
def test_an_unknown_table_in_a_known_domain_and_layer_is_named_without_guessing_another(
    tmp_path: Path, style: str, prefix: str
):
    project = init(tmp_path, style)

    failure = failure_reading(project, f"{prefix}.dim_dates")

    assert failure["message"] == f"`{prefix}` has no table `dim_dates`."
    assert failure["fix"] == (
        "Add a Gold Model in `domains/sales/models/gold/` or a Seed in `domains/sales/seeds/`"
        " called `dim_dates`, or correct the name."
    )


@pytest.mark.parametrize(
    ("written", "fix"),
    [
        (
            "silver.shop.customers",
            "Add a Source in `systems/shop/sources/` called `customers`, or correct the name.",
        ),
        (
            "bronze.shop.customers",
            "Add a Source in `systems/shop/sources/` called `customers`, or correct the name.",
        ),
        (
            "gold.sales.customers",
            "Add a Gold Model in `domains/sales/models/gold/` or a Seed in"
            " `domains/sales/seeds/` called `customers`, or correct the name.",
        ),
    ],
)
def test_an_unknown_table_says_what_makes_a_table_in_its_layer(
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
        " `marketing` isn't a Source System or Domain in this project. Its only Source System is"
        " shop, and its only Domain is sales."
    )
    assert failure["fix"] == (
        "Correct the Layer, or add it to `naming.layers.models` in the Platform Contract."
        " Correct it, or add it to `systems:` or `domains:` in the Platform Contract."
    )


def test_under_environment_catalogs_an_unknown_prefix_lists_the_valid_ones(tmp_path: Path):
    project = init(tmp_path, "environment-catalogs")

    failure = failure_reading(project, "marketing_gold.fct_leads")

    assert failure["message"] == (
        "`marketing_gold` isn't a Source System's or Domain's Layer in this project. Its Layers"
        " are written shop_bronze, shop_silver and sales_gold."
    )
    assert failure["fix"] == (
        "Correct the name to one of these, or add its Source System to `systems:`, its Domain to"
        " `domains:` or its Layer to `naming.layers.models` in the Platform Contract."
    )


def test_a_project_with_one_source_system_and_one_domain_names_each_as_its_only_one(
    tmp_path: Path,
):
    project = init(tmp_path, "layer-catalogs")

    failure = failure_reading(project, "gold.marketing.fct_leads")

    assert failure["message"] == (
        "`marketing` isn't a Source System or Domain in this project. Its only Source System is"
        " shop, and its only Domain is sales."
    )


@pytest.mark.parametrize(
    ("style", "written", "logical"),
    [
        ("layer-catalogs", "prod_silver.shop.orders", "silver.shop.orders"),
        ("system-and-domain-catalogs", "prod_shop.silver.orders", "shop.silver.orders"),
    ],
)
def test_a_real_name_in_an_undeclared_environment_is_a_real_name_not_an_unknown_part(
    tmp_path: Path, style: str, written: str, logical: str
):
    project = init(tmp_path, style)

    failure = failure_reading(project, written, rule="NSX205")

    assert failure["message"] == (
        f"{written} is a real table name, which names one Environment."
        " `prod` isn't an Environment in this project. Its only Environment is dev."
    )
    assert failure["fix"] == (
        f"Use its Logical Name, {logical}, so the same SQL works in every Environment."
    )


def test_a_real_name_with_an_unknown_domain_names_the_domain(tmp_path: Path):
    project = init(tmp_path, "layer-catalogs")

    failure = failure_reading(project, "dev_silver.finance.orders", rule="NSX205")

    assert failure["message"] == (
        "dev_silver.finance.orders is a real table name, which names one Environment."
        " `finance` isn't a Source System or Domain in this project. Its only Source System is"
        " shop, and its only Domain is sales."
    )
    assert failure["fix"] == (
        "Use its Logical Name, silver.finance.orders, so the same SQL works in every"
        " Environment. Correct it, or add it to `systems:` or `domains:` in the Platform"
        " Contract."
    )


def test_a_real_name_in_a_declared_environment_with_an_unknown_domain_is_read_from_the_front(
    tmp_path: Path,
):
    project = init(tmp_path, "system-and-domain-catalogs")

    failure = failure_reading(project, "dev_marketing.silver.orders", rule="NSX205")

    assert failure["message"] == (
        "dev_marketing.silver.orders is a real table name, which names one Environment."
        " `marketing` isn't a Source System or Domain in this project. Its only Source System is"
        " shop, and its only Domain is sales."
    )


def test_a_domain_starting_with_an_environments_name_is_still_read_as_a_logical_name(
    tmp_path: Path,
):
    project = init(tmp_path, "system-and-domain-catalogs", domains=("dev_tools",))

    failure = failure_reading(project, "dev_tools.gold.events")

    assert failure["message"] == "`dev_tools.gold` has no table `events`."
