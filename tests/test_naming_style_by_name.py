"""The Platform Contract keeps the Naming Style by name."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nimblestax import names
from nimblestax.cli import app
from nimblestax.kinds.platform import Platform
from nimblestax.load.project import load

PLATFORM = "nimblestax.platform.yaml"

runner = CliRunner()


def nsx(project: Path, *args: str):
    return runner.invoke(app, [*args, "--project", str(project)])


@pytest.fixture
def project(tmp_path: Path) -> Path:
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    return tmp_path


def failures(project: Path) -> list[dict]:
    result = nsx(project, "validate", "--json")
    assert result.exit_code == 1, result.output
    return json.loads(result.stdout)["diagnostics"]


def contract_text(naming: str) -> str:
    return (
        "kind: platform\nversion: 1\nname: shop\nenvironments:\n  dev:\n"
        "    host: https://dev.example.com\n    role: development\n"
        f"naming:\n{naming}  layers:\n    models: [gold]\n"
        "domains:\n  - sales\n"
    )


@pytest.mark.parametrize("style", names.NAMING_STYLES)
def test_a_contract_takes_each_style(project: Path, style: str):
    (project / PLATFORM).write_text(contract_text(f"  style: {style}\n"))

    assert load(project).platform.naming.style == style


def test_a_contract_no_longer_takes_domain_catalogs(project: Path):
    (project / PLATFORM).write_text(contract_text("  style: domain-catalogs\n"))

    [diagnostic] = failures(project)

    assert diagnostic["rule"] == "NSX106"
    assert diagnostic["message"].startswith("naming.style: ")
    assert "system-and-domain-catalogs" in diagnostic["message"]


@pytest.mark.parametrize("style", ["custom", "Domain-Catalogs", "single-catalog"])
def test_a_contract_with_any_other_style_fails_naming_the_field(project: Path, style: str):
    (project / PLATFORM).write_text(contract_text(f"  style: {style}\n"))

    [diagnostic] = failures(project)

    assert diagnostic["rule"] == "NSX106"
    assert diagnostic["message"].startswith("naming.style: ")
    assert "layer-catalogs" in diagnostic["message"]


@pytest.mark.parametrize(
    "naming",
    [
        '  style: layer-catalogs\n  catalog: "{env}_{domain}"\n',
        '  catalog: "{env}_{domain}"\n  schema: "{layer}"\n',
        '  schema: "{layer}"\n',
    ],
)
def test_a_contract_with_patterns_fails_with_nsx124(project: Path, naming: str):
    (project / PLATFORM).write_text(contract_text(naming))

    [diagnostic] = failures(project)

    assert diagnostic["rule"] == "NSX124"
    assert "`style`" in diagnostic["fix"]
    assert "version" not in diagnostic["message"] + diagnostic["fix"]


@pytest.mark.parametrize("style", names.NAMING_STYLES)
def test_init_writes_the_style_by_name_under_a_comment_listing_every_style(
    tmp_path: Path, style: str
):
    assert runner.invoke(app, ["init", str(tmp_path), "--naming-style", style]).exit_code == 0

    text = (tmp_path / PLATFORM).read_text()
    assert yaml.safe_load(text)["version"] == 1
    assert yaml.safe_load(text)["naming"] == {"style": style, "layers": {"models": ["gold"]}}
    comment = text.split("naming:\n", 1)[1].split("  style:", 1)[0]
    for listed, table, logical in [
        ("system-and-domain-catalogs", "prod_sales.silver.orders", "sales.silver.orders"),
        ("layer-catalogs", "prod_silver.sales.orders", "silver.sales.orders"),
        ("environment-catalogs", "prod.sales_silver.orders", "sales_silver.orders"),
    ]:
        line = next(line for line in comment.splitlines() if listed in line)
        assert table in line and f"written {logical}" in line
    assert "https://nimblestax.com/docs/concepts/naming" in comment
    assert "default" not in comment  # It describes the choices, not the one picked.


def contract(style: str) -> Platform:
    return Platform.model_validate(
        {
            "kind": "platform",
            "version": 1,
            "name": "shop",
            "environments": {
                "dev": {"host": "https://dev.example.com", "role": "development"},
                "prd": {},
            },
            "naming": {"style": style, "layers": {"models": ["marts", "serving"]}},
            "domains": ["sales", "finance"],
        }
    )


@pytest.mark.parametrize(
    ("style", "catalog", "schema"),
    [
        ("system-and-domain-catalogs", "{env}_{domain}", "{layer}"),
        ("layer-catalogs", "{env}_{layer}", "{domain}"),
        ("environment-catalogs", "{env}", "{domain}_{layer}"),
    ],
)
def test_each_style_gives_every_environment_domain_and_layer_its_own_schema(
    style: str, catalog: str, schema: str
):
    catalogs, schemas = names.platform_objects(contract(style))

    pairs = [
        (env, domain, layer)
        for env in ("dev", "prd")
        for domain in ("sales", "finance")
        for layer in ("bronze", "silver", "marts", "serving")
    ]
    expected = [
        f"{catalog.format(env=e, domain=d, layer=lay)}.{schema.format(env=e, domain=d, layer=lay)}"
        for e, d, lay in pairs
    ]
    assert schemas == expected
    assert len(set(schemas)) == len(pairs)
    assert set(catalogs) == {name.split(".")[0] for name in expected}


@pytest.mark.parametrize(
    ("style", "real"),
    [
        ("system-and-domain-catalogs", "prd_finance.silver.invoices"),
        ("layer-catalogs", "prd_silver.finance.invoices"),
        ("environment-catalogs", "prd.finance_silver.invoices"),
    ],
)
def test_a_real_name_in_any_style_points_back_to_its_own_domain(
    project: Path, style: str, real: str
):
    text = contract_text(f"  style: {style}\n")
    text = text.replace("domains:\n  - sales\n", "domains:\n  - sales\n  - finance\n")
    (project / PLATFORM).write_text(text.replace("naming:", "  prd: {}\nnaming:"))

    found = names.table_for_real_name(load(project), tuple(real.split(".")))

    assert found == names.Table("finance", "silver", "invoices")
