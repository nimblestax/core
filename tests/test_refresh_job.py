"""One Job per Environment runs every pipeline. A task waits only for the pipelines whose tables it
reads, so a failure skips only what depends on it."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from nimblestax.cli import app
from nimblestax.deploy import pinned_cli
from nimblestax.load.project import load

runner = CliRunner()


def nsx(project: Path, *args: str):
    return runner.invoke(app, [*args, "--project", str(project)])


def init(project: Path, *args: str) -> Path:
    """The project `nsx init` writes, with a `finance` Domain beside `sales`."""
    assert runner.invoke(app, ["init", str(project), *args]).exit_code == 0
    platform = project / "nimblestax.platform.yaml"
    platform.write_text(platform.read_text().replace("  - sales\n", "  - sales\n  - finance\n"))
    return project


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return init(tmp_path)


def add_domain(project: Path, domain: str) -> None:
    platform = project / "nimblestax.platform.yaml"
    platform.write_text(platform.read_text().replace("  - sales\n", f"  - sales\n  - {domain}\n"))


def write_source(project: Path, system: str, name: str) -> None:
    """A Source in a Source System, listed in the Platform Contract if it isn't already."""
    platform = project / "nimblestax.platform.yaml"
    if f"  - {system}\n" not in platform.read_text():
        text = platform.read_text().replace("  - shop\n", f"  - shop\n  - {system}\n")
        platform.write_text(text)
    folder = project / "systems" / system / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(
        f"kind: source\nversion: 1\npath: /Volumes/{{env}}_{system}/bronze/landing/{name}\n"
        "format: json\n"
    )


def write_model(project: Path, domain: str, name: str, query: str) -> None:
    folder = project / "domains" / domain / "models/gold"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(
        f"kind: model\nversion: 1\nsql: {name}.sql\nowner: sales-analytics\n"
    )
    (folder / f"{name}.sql").write_text(query)


def set_environments(project: Path, block: str) -> None:
    platform = project / "nimblestax.platform.yaml"
    text = platform.read_text()
    start, end = text.index("environments:\n"), text.index("naming:\n")
    platform.write_text(text[:start] + block + text[end:])


def compiled(project: Path) -> dict:
    result = nsx(project, "compile")
    assert result.exit_code == 0, result.output
    return yaml.safe_load((project / "build/databricks.yaml").read_text())


def waits_for(bundle: dict) -> dict[str, set[str]]:
    [job] = bundle["resources"]["jobs"].values()
    return {
        task["task_key"]: {needed["task_key"] for needed in task.get("depends_on", [])}
        for task in job["tasks"]
    }


def test_a_domain_waits_only_for_the_source_systems_whose_silver_it_reads(project: Path):
    write_source(project, "billing", "invoices")
    write_source(project, "billing", "ledger")
    write_source(project, "crm", "contacts")
    write_model(project, "finance", "fct_ledger", "SELECT * FROM billing.silver.ledger")
    write_model(
        project,
        "sales",
        "fct_revenue",
        "SELECT o.order_id FROM shop.silver.orders o JOIN billing.silver.invoices i"
        " ON o.order_id = i.order_id",
    )

    assert waits_for(compiled(project)) == {
        "shop_ingest": set(),
        "billing_ingest": set(),
        "crm_ingest": set(),
        "sales_gold": {"shop_ingest", "billing_ingest"},
        "finance_gold": {"billing_ingest"},
    }


def test_unrelated_domains_share_no_task_dependency(project: Path):
    write_source(project, "billing", "ledger")
    write_model(project, "finance", "fct_ledger", "SELECT * FROM billing.silver.ledger")

    assert waits_for(compiled(project)) == {
        "shop_ingest": set(),
        "billing_ingest": set(),
        "sales_gold": {"shop_ingest"},
        "finance_gold": {"billing_ingest"},
    }


def test_a_domain_that_reads_the_shared_domains_gold_waits_for_it(project: Path):
    add_domain(project, "shared")
    write_source(project, "calendar", "days")
    write_model(project, "shared", "dim_calendar", "SELECT * FROM calendar.silver.days")
    write_model(project, "finance", "fct_days", "SELECT * FROM shared.gold.dim_calendar")

    assert waits_for(compiled(project)) == {
        "shop_ingest": set(),
        "calendar_ingest": set(),
        "sales_gold": {"shop_ingest"},
        "shared_gold": {"calendar_ingest"},
        "finance_gold": {"shared_gold"},
    }


def validated(project: Path, workspace: str, target: str) -> dict:
    """The resources `databricks bundle validate` reads from the package for one target."""
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(project),
        "DATABRICKS_HOST": workspace,
        "DATABRICKS_TOKEN": "not-a-real-token",
    }
    result = subprocess.run(
        [pinned_cli.databricks(), "bundle", "validate", "--target", target, "--output", "json"],
        cwd=project / "build",
        env=environment,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["resources"]


def test_environments_in_one_workspace_each_get_their_own_job_and_pipelines(
    tmp_path: Path, stub_workspace: str
):
    project = init(tmp_path, "--host", stub_workspace)
    set_environments(
        project,
        f"environments:\n  dev:\n    host: {stub_workspace}\n    role: development\n"
        "  test: {}\n",
    )
    compiled(project)

    name = load(project).platform.name
    for env in ("dev", "test"):
        resources = validated(project, stub_workspace, env)
        [job] = resources["jobs"].values()
        pipelines = {pipeline["name"] for pipeline in resources["pipelines"].values()}
        assert job["name"] == f"{name}_{env}_refresh"
        assert pipelines == {f"{name}_{env}_shop_ingest", f"{name}_{env}_sales_gold"}


DAILY = "    schedule:\n      cron: 0 0 6 * * ?\n      timezone: Australia/Sydney\n"


def test_each_environment_runs_on_its_own_schedule_paused_outside_production_by_default(
    tmp_path: Path, stub_workspace: str
):
    project = init(tmp_path, "--host", stub_workspace)
    set_environments(
        project,
        f"environments:\n  dev:\n    host: {stub_workspace}\n    role: development\n{DAILY}"
        f"  test:\n{DAILY}  prod:\n    role: production\n{DAILY}",
    )
    compiled(project)

    for env, paused in (("dev", "PAUSED"), ("test", "PAUSED"), ("prod", "UNPAUSED")):
        [job] = validated(project, stub_workspace, env)["jobs"].values()
        assert job["schedule"] == {
            "quartz_cron_expression": "0 0 6 * * ?",
            "timezone_id": "Australia/Sydney",
            "pause_status": paused,
        }


def test_an_environment_can_say_whether_its_schedule_is_paused(project: Path):
    set_environments(
        project,
        "environments:\n  dev:\n    host: https://dev.example.com\n    role: development\n"
        f"{DAILY}      paused: false\n  prod:\n    role: production\n{DAILY}      paused: true\n",
    )

    targets = compiled(project)["targets"]

    assert targets["dev"]["resources"]["jobs"]["refresh"]["schedule"]["pause_status"] == "UNPAUSED"
    assert targets["prod"]["resources"]["jobs"]["refresh"]["schedule"]["pause_status"] == "PAUSED"


def test_an_environment_with_no_schedule_runs_only_when_deployed(project: Path):
    bundle = compiled(project)

    assert "resources" not in bundle["targets"]["dev"]
    assert "schedule" not in bundle["resources"]["jobs"]["refresh"]
