"""`nsx init`: writes a working project from the packaged templates."""

import json
import re
from collections.abc import Callable
from importlib.metadata import version
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from nimblestax import names
from nimblestax.diagnostics import USAGE_OR_ENVIRONMENT, Failure, error
from nimblestax.kinds import KINDS, json_schemas, platform

PLACEHOLDER_HOST = "https://your-workspace.cloud.databricks.com"
SCHEMA_FOLDER = Path(".nimblestax/schemas")

# Templates that take values. The rest are copied as they are.
FILLED_IN = {"nimblestax.platform.yaml", "orders.yaml", "fct_orders.sql"}


def refuse_existing_project(root: Path) -> None:
    """Writing over a project would lose its Platform Contract and every edited starter file."""
    if (root / platform.FILE_NAME).exists():
        found = error(
            "NSX909",
            platform.FILE_NAME,
            f"{root} already holds a Nimblestax project.",
            "Run `nsx init` in another folder, or give it one, as `nsx init <folder>`.",
        )
        raise Failure([found], USAGE_OR_ENVIRONMENT)


def require_project(root: Path) -> None:
    """For a command that writes into a project, so it never writes into another folder."""
    if not (root / platform.FILE_NAME).is_file():
        found = error(
            "NSX107",
            platform.FILE_NAME,
            f"{root} holds no Nimblestax project, so there's no `{platform.FILE_NAME}` to read.",
            "Run the command in a project's folder, or give it one with `--project <folder>`.",
        )
        raise Failure([found], USAGE_OR_ENVIRONMENT)


def write_project(root: Path, host: str, ci: str, naming_style: str) -> None:
    name = re.sub(r"\W+", "_", root.resolve().name).strip("_").lower()
    # The starter Source reads a volume in the shop Source System's bronze, wherever the style
    # puts it.
    catalog, schema = names.real_names(naming_style, "{env}", "shop", "bronze")
    path = f"/Volumes/{catalog}/{schema}/landing/orders"
    # Every style, so the comment stays true whichever one the file names.
    styles = "\n".join(
        f"  #   {style:<28}{real:<33}written {logical}"
        for style in names.NAMING_STYLES
        for logical, real in [names.example(style)]
    )
    # The starter Gold Model reads the starter Source's silver by its Logical Name in this style.
    orders = names.logical_name(naming_style, names.Table("shop", "silver", "orders"))
    values = {
        "host": host,
        "name": name,
        "style": naming_style,
        "styles": styles,
        "path": path,
        "orders": orders,
    }
    templates = files("nimblestax") / "templates"
    _copy(templates / "project", root, lambda name, text: _filled_in(name, text, values))
    _copy(templates / "ci" / ci, root)
    _write_schemas(root)


def examples() -> list[str]:
    """The example projects `nsx init --example` writes, by name."""
    return sorted(
        entry.name for entry in (files("nimblestax") / "examples").iterdir() if entry.is_dir()
    )


def refuse_unknown_example(example: str) -> None:
    known = examples()
    if example not in known:
        found = error(
            "NSX916",
            "",
            f"`{example}` isn't an example Nimblestax ships.",
            f"Use one of: {', '.join(known)}.",
        )
        raise Failure([found], USAGE_OR_ENVIRONMENT)


def write_example(root: Path, example: str, host: str, ci: str) -> None:
    """An example is written as it ships, so its files match the docs, with only the host given."""

    def hosted(name: str, text: str) -> str:
        return text.replace(PLACEHOLDER_HOST, host)

    _copy(files("nimblestax") / "examples" / example, root, hosted)
    _copy(files("nimblestax") / "templates" / "ci" / ci, root)
    _write_schemas(root)


def _filled_in(name: str, text: str, values: dict[str, str]) -> str:
    return text.format(**values) if name in FILLED_IN else text


def _write_schemas(root: Path) -> None:
    """A copy in the project, so editors check config offline and before any release."""
    folder = root / SCHEMA_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    for kind in KINDS:
        for number, schema in json_schemas(kind).items():
            (folder / f"{kind}.v{number}.json").write_text(json.dumps(schema, indent=2) + "\n")


def _copy(
    template: Traversable, target: Path, change: Callable[[str, str], str] = lambda _, text: text
) -> None:
    """Copies a folder of text files, passing each file's name and text through `change`."""
    target.mkdir(parents=True, exist_ok=True)
    for entry in template.iterdir():
        if entry.is_dir():
            _copy(entry, target / entry.name, change)
            continue
        text = change(entry.name, entry.read_text())
        destination = ".gitignore" if entry.name == "gitignore" else entry.name
        (target / destination).write_text(text.replace("NIMBLESTAX_VERSION", version("nimblestax")))
