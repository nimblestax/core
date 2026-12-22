"""Turns a Project into generated code: one file per table group, same in every Environment."""

import hashlib
import shutil
from pathlib import Path

from nimblestax import names, sql
from nimblestax.build import bundle
from nimblestax.build import package as build_package
from nimblestax.kinds import model, seed, source
from nimblestax.load.project import Project
from nimblestax.names import Table

BUILD_FOLDER = "build"
STREAMING_TABLE = "streaming_table"
MATERIALIZED_VIEW = "materialized_view"


def generated_files(project: Project) -> dict[Path, str]:
    """Generated code by path relative to the package, using placeholders."""
    files: dict[Path, str] = {}
    bronze_layer, silver_layer = project.platform.source_layers
    for item in project.sources:
        bronze = names.placeholders(Table(item.system, bronze_layer, item.name))
        silver = names.placeholders(Table(item.system, silver_layer, item.name))
        quarantine = names.placeholders(Table(item.system, silver_layer, item.quarantine))
        files[_ingest_file(item)] = source.generate(
            item, names.path_placeholder(item), bronze, silver, quarantine
        )
    for item in project.seeds:
        target = names.placeholders(Table(item.domain, project.platform.seed_layer, item.name))
        files[_gold_file(item)] = seed.generate(item, target)
    for item in project.models:
        layer = item.layer
        target = names.placeholders(Table(item.domain, layer, item.name))
        path = _gold_file(item)
        query = sql.escape_placeholders(item.query)
        rewritten = sql.rewrite(query, lambda written: _placeholders(project, written))
        files[path] = model.generate(item, target, rewritten, sql.streams(item.query))
    return files


def _ingest_file(item: source.Source) -> Path:
    """A Source's generated file, in its Source System's ingest pipeline."""
    return Path("src") / item.system / bundle.INGEST / f"{item.name}.sql"


def _gold_file(item: seed.Seed | model.Model) -> Path:
    """A Seed's or Gold Model's generated file, in its Domain's gold pipeline."""
    return Path("src") / item.domain / bundle.GOLD / f"{item.name}.sql"


def _placeholders(project: Project, written: sql.Written) -> str | None:
    """A Logical Name as generated code refers to it, or None for a name that isn't one."""
    table = names.table_named(project.platform, written)
    return names.placeholders(table) if table else None


def tables(project: Project) -> dict[str, dict]:
    """Each table the package writes, by Logical Name, with its type and generated file.

    `definition` is a checksum of what makes the table, so the Plan can tell which tables a
    change touches. A Gold Model's leaves out its columns, which `columns` holds, by name, when
    the SQL names them, so the Plan can tell a new column from any other change.
    """
    found: dict[str, dict] = {}
    files = generated_files(project)
    bronze_layer, silver_layer = project.platform.source_layers

    def add(name: Table, kind: str, path: Path, made_of: str, **more: dict) -> None:
        found[names.logical_name(project.platform.naming.style, name)] = {
            "type": kind,
            "file": path.as_posix(),
            "definition": _checksum(f"{kind}\n{made_of}"),
            **more,
        }

    for item in project.sources:
        path = _ingest_file(item)
        add(Table(item.system, bronze_layer, item.name), STREAMING_TABLE, path, files[path])
        add(Table(item.system, silver_layer, item.name), STREAMING_TABLE, path, files[path])
        if item.silver.quarantining:
            quarantine = Table(item.system, silver_layer, item.quarantine)
            add(quarantine, STREAMING_TABLE, path, files[path])
    for item in project.seeds:
        path = _gold_file(item)
        seeded = Table(item.domain, project.platform.seed_layer, item.name)
        add(seeded, MATERIALIZED_VIEW, path, files[path])
    for item in project.models:
        path = _gold_file(item)
        kind = STREAMING_TABLE if sql.streams(item.query) else MATERIALIZED_VIEW
        named = sql.columns(item.query)
        more = {"columns": {c: _checksum(made) for c, made in named.items()}} if named else {}
        name = Table(item.domain, item.layer, item.name)
        add(name, kind, path, sql.without_columns(item.query), **more)
    return dict(sorted(found.items()))


def _checksum(text: str) -> str:
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"


def write_package(project: Project, preview: bundle.Preview | None = None) -> Path:
    """The Build Package: generated code, every target's settings, then the checksum record."""
    package = project.root / BUILD_FOLDER
    shutil.rmtree(package, ignore_errors=True)
    package.mkdir()
    for relative, content in generated_files(project).items():
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    (package / "databricks.yaml").write_text(bundle.render(project, preview))
    build_package.write_record(package, project.root, tables(project))
    return package


def print_for(project: Project, env: str) -> str:
    """Every generated file as runnable SQL for one Environment."""
    code = "\n".join(generated_files(project).values())
    return names.resolve(code, project, env)
