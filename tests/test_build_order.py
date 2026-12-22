"""Reads follow a fixed build order: any Domain reads any Source System's silver, nobody reads
another Domain's gold, and the Shared Domain's gold is read by every Domain."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nimblestax.cli import app

runner = CliRunner()


def nsx(project: Path, *args: str):
    return runner.invoke(app, [*args, "--project", str(project)])


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """The project `nsx init` writes, with a `billing` Source System beside `shop`, and
    `finance` and `shared` Domains beside `sales`."""
    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    platform = tmp_path / "nimblestax.platform.yaml"
    platform.write_text(
        platform.read_text()
        .replace("  - shop\n", "  - shop\n  - billing\n")
        .replace("  - sales\n", "  - sales\n  - finance\n  - shared\n")
    )
    return tmp_path


def write_source(project: Path, system: str, name: str, silver: str = "") -> None:
    folder = project / "systems" / system / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(
        f"kind: source\nversion: 1\npath: /Volumes/{{env}}_{system}/bronze/landing/{name}\n"
        f"format: json\n{silver}"
    )


def write_model(project: Path, domain: str, name: str, query: str) -> str:
    folder = project / "domains" / domain / "models/gold"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(
        f"kind: model\nversion: 1\nsql: {name}.sql\nowner: sales-analytics\n"
    )
    (folder / f"{name}.sql").write_text(query)
    return f"domains/{domain}/models/gold/{name}.sql"


def failures(project: Path) -> list[dict]:
    result = nsx(project, "validate", "--json")
    assert result.exit_code == 1, result.output
    return json.loads(result.stdout)["diagnostics"]


def assert_passes(project: Path) -> None:
    result = nsx(project, "validate", "--json")
    assert result.exit_code == 0, result.output


def test_reading_another_domains_gold_fails_and_a_source_systems_silver_passes(project: Path):
    write_source(project, "billing", "invoices")
    write_model(project, "finance", "fct_invoices", "SELECT * FROM billing.silver.invoices")
    file = write_model(project, "sales", "fct_billed", "SELECT * FROM finance.gold.fct_invoices")

    [failure] = failures(project)

    assert failure["rule"] == "NSX209"
    assert failure["name"] == "cross-domain-read"
    assert failure["file"] == file
    assert failure["line"] == 1
    assert "finance.gold.fct_invoices" in failure["message"]
    assert "billing.silver.invoices" not in failure["message"]
    assert failure["fix"]

    write_model(project, "sales", "fct_billed", "SELECT * FROM billing.silver.invoices")

    assert_passes(project)


def test_every_domain_reads_the_shared_domains_gold(project: Path):
    write_model(project, "shared", "dim_country", "SELECT 'NZ' AS code")
    write_model(project, "sales", "fct_by_country", "SELECT * FROM shared.gold.dim_country")
    write_model(project, "finance", "fct_by_country", "SELECT * FROM shared.gold.dim_country")

    assert_passes(project)


def test_the_shared_domain_does_not_read_a_domains_gold(project: Path):
    file = write_model(project, "shared", "dim_order", "SELECT * FROM sales.gold.fct_orders")

    [failure] = failures(project)

    assert failure["rule"] == "NSX209"
    assert failure["file"] == file
    assert "sales.gold.fct_orders" in failure["message"]


def test_another_domains_gold_fails_naming_the_shared_domain_as_the_fix(project: Path):
    write_model(project, "finance", "fct_invoices", "SELECT 1 AS id")
    write_model(project, "sales", "fct_billed", "SELECT * FROM finance.gold.fct_invoices")

    [failure] = failures(project)

    assert "Nobody reads another Domain's gold" in failure["message"]
    assert "Shared Domain" in failure["fix"]


def test_every_domain_and_the_shared_domain_read_any_source_systems_silver(project: Path):
    write_source(project, "billing", "invoices")
    query = "SELECT * FROM shop.silver.orders JOIN billing.silver.invoices USING (id)"
    write_model(project, "shared", "dim_customer", query)
    write_model(project, "finance", "fct_billed", query)

    assert_passes(project)


def test_a_source_systems_quarantine_table_is_read_like_its_silver(project: Path):
    write_source(
        project,
        "billing",
        "invoices",
        "silver:\n  expectations:\n    - name: positive\n      expect: amount > 0\n",
    )
    write_model(project, "sales", "fct_rejects", "SELECT * FROM billing.silver.invoices_quarantine")

    assert_passes(project)


def write_seed(project: Path, domain: str, name: str) -> None:
    folder = project / "domains" / domain / "seeds"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(
        f"kind: seed\nversion: 1\nfile: {name}.csv\ncolumns:\n  code: STRING\n"
    )
    (folder / f"{name}.csv").write_text("code\nNZ\n")


def test_a_seed_is_read_in_its_own_domain_and_from_the_shared_domain_only(project: Path):
    write_seed(project, "finance", "cost_centres")
    write_seed(project, "shared", "countries")
    write_model(project, "finance", "fct_costs", "SELECT * FROM finance.gold.cost_centres")
    write_model(project, "sales", "fct_by_country", "SELECT * FROM shared.gold.countries")
    assert_passes(project)

    write_model(project, "sales", "fct_costs", "SELECT * FROM finance.gold.cost_centres")

    [failure] = failures(project)
    assert failure["rule"] == "NSX209"


def test_a_gold_model_reading_bronze_fails_naming_silver(project: Path):
    file = write_model(project, "sales", "fct_raw", "SELECT *\nFROM shop.bronze.orders")

    [failure] = failures(project)

    assert failure["rule"] == "NSX210"
    assert failure["name"] == "read-against-build-order"
    assert failure["file"] == file
    assert failure["line"] == 2
    assert "shop.bronze.orders" in failure["message"]
    assert "shop.silver.orders" in failure["fix"]


def test_another_source_systems_bronze_fails_once_against_the_build_order(project: Path):
    write_source(project, "billing", "invoices")
    write_model(project, "sales", "fct_raw", "SELECT * FROM billing.bronze.invoices")

    [failure] = failures(project)

    assert failure["rule"] == "NSX210"


UPSERT = "silver:\n  keys: [id]\n  sequence_by: updated_at\n"


@pytest.mark.parametrize("scd", ["1", "2"])
def test_a_stream_of_upsert_silver_fails_and_a_batch_read_passes(project: Path, scd: str):
    write_source(project, "shop", "customers", f"{UPSERT}  scd: {scd}\n")
    file = write_model(
        project, "sales", "fct_customers", "SELECT *\nFROM STREAM(shop.silver.customers)"
    )

    [failure] = failures(project)

    assert failure["rule"] == "NSX211"
    assert failure["name"] == "stream-of-upsert-silver"
    assert failure["file"] == file
    assert failure["line"] == 2
    assert "shop.silver.customers" in failure["message"]
    assert "STREAM" in failure["fix"]

    write_model(project, "sales", "fct_customers", "SELECT * FROM shop.silver.customers")

    assert_passes(project)


def test_a_stream_of_append_silver_passes(project: Path):
    write_model(project, "sales", "fct_events", "SELECT * FROM STREAM(shop.silver.orders)")

    assert_passes(project)


def test_a_stream_of_another_source_systems_upsert_silver_fails(project: Path):
    write_source(project, "billing", "invoices", UPSERT)
    write_model(
        project, "sales", "fct_billed", "SELECT * FROM STREAM(billing.silver.invoices) AS i"
    )

    [failure] = failures(project)

    assert failure["rule"] == "NSX211"


def test_domains_reading_each_others_gold_fail_on_each_read_not_as_a_loop(project: Path):
    write_model(project, "sales", "fct_a", "SELECT * FROM finance.gold.fct_b")
    write_model(project, "finance", "fct_b", "SELECT * FROM sales.gold.fct_a")

    assert sorted(failure["rule"] for failure in failures(project)) == ["NSX209", "NSX209"]
