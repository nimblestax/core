"""Name mapping: the only module that builds a real table name."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nimblestax.statements import escaped

if TYPE_CHECKING:
    # Only for annotations, because the platform Kind reads the Naming Styles from here.
    from nimblestax.kinds.platform import Platform
    from nimblestax.kinds.source import Source
    from nimblestax.load.project import Project

PLACEHOLDER = re.compile(r"\$\{(\w+)\}")

# Each Naming Style's catalog and schema patterns, in the order `nsx init` offers them.
# A Source System's tables are in its source Layers, and a Domain's in the model Layers.
NAMING_STYLES = {
    "system-and-domain-catalogs": ("{env}_{system_or_domain}", "{layer}"),
    "layer-catalogs": ("{env}_{layer}", "{system_or_domain}"),
    "environment-catalogs": ("{env}", "{system_or_domain}_{layer}"),
}


def real_names(style: str, env: str, system_or_domain: str, layer: str) -> tuple[str, str]:
    """The catalog and schema that hold one Environment's tables for a Source System or Domain,
    and one of its Layers."""
    catalog, schema = NAMING_STYLES[style]
    parts = {"env": env, "system_or_domain": system_or_domain, "layer": layer}
    return catalog.format(**parts), schema.format(**parts)


def example(style: str) -> tuple[str, str]:
    """The salesforce Source System's silver `accounts` under a Naming Style: its Logical Name,
    and its real name in prod."""
    accounts = Table("salesforce", "silver", "accounts")
    return logical_name(style, accounts), real_name(style, "prod", accounts)


@dataclass(frozen=True)
class Table:
    """A table, by its Source System or Domain, its Layer and its own name. Always lowercase,
    because Databricks matches names whatever their case.

    How it's written, its Logical Name, depends on the Naming Style: see `logical_name`.
    """

    system_or_domain: str
    layer: str
    entity: str

    def __post_init__(self) -> None:
        for part in ("system_or_domain", "layer", "entity"):
            object.__setattr__(self, part, getattr(self, part).lower())


def real_name(style: str, env: str, table: Table, prefix: str = "") -> str:
    """The table's name in one Environment, or with `prefix` on its schema, in a Preview
    Environment."""
    catalog, schema = real_names(style, env, table.system_or_domain, table.layer)
    return f"{catalog}.{prefix}{schema}.{table.entity}"


def logical_name(style: str, table: Table) -> str:
    """The table's real name without the Environment: `silver.salesforce.accounts` under
    `layer-catalogs`, and `salesforce_silver.accounts` under `environment-catalogs`."""
    return ".".join((*logical_prefix(style, table.system_or_domain, table.layer), table.entity))


def logical_name_parts(style: str) -> int:
    """How many parts a Logical Name has under a style: three, or two under
    `environment-catalogs`."""
    return len(logical_prefix(style, "system_or_domain", "layer")) + 1


def logical_prefix_patterns(style: str) -> tuple[str, ...]:
    """The patterns of the parts before a table's own name: the style's real-name patterns with
    the Environment taken out, such as `("{layer}", "{system_or_domain}")` under
    `layer-catalogs`."""
    catalog, schema = NAMING_STYLES[style]
    without_env = catalog.removeprefix("{env}").removeprefix("_")
    return (without_env, schema) if without_env else (schema,)


def logical_prefix(style: str, system_or_domain: str, layer: str) -> tuple[str, ...]:
    """The parts before the table's own name, built from the style's real-name patterns, so a
    Logical Name and a real name can't drift apart."""
    parts = {"system_or_domain": system_or_domain, "layer": layer}
    return tuple(pattern.format(**parts).lower() for pattern in logical_prefix_patterns(style))


def placeholders(name: Table) -> str:
    """The table as generated code refers to it, the same in every Environment."""
    catalog = catalog_setting(name.system_or_domain, name.layer)
    schema = schema_setting(name.system_or_domain, name.layer)
    return f"${{{catalog}}}.${{{schema}}}.{name.entity}"


def catalog_setting(system_or_domain: str, layer: str) -> str:
    """The placeholder for a Source System or Domain's catalog for one Layer, keyed in lowercase
    like Logical Names."""
    return f"catalog_{system_or_domain}_{layer}".lower()


def schema_setting(system_or_domain: str, layer: str) -> str:
    return f"schema_{system_or_domain}_{layer}".lower()


def path_placeholder(source: Source) -> str:
    """Where a Source's files land as generated code refers to it, the same in every Environment."""
    return f"${{{_path_setting(source)}}}"


def settings(project: Project, env: str) -> dict[str, str]:
    """The value of every placeholder in one Environment."""
    platform = project.platform
    values = {}
    for system_or_domain, layer in platform.pairings:
        catalog, schema = real_names(platform.naming.style, env, system_or_domain, layer)
        values[catalog_setting(system_or_domain, layer)] = catalog
        values[schema_setting(system_or_domain, layer)] = schema
    for source in project.sources:
        # Escaped, because generated code substitutes it between the quotes of a string literal.
        values[_path_setting(source)] = escaped(source.path_in(env))
    return values


# A Preview Environment is named by its prefix, and lives in the Development Environment's catalogs.
# The two prefixes start differently, so a person's preview and a pull request's never share one.
PERSONAL = "u_"
PULL_REQUEST = "pr"


# A user name's part before the `@` that reads back from its cleaned form: words joined by dots.
PLAIN_USER = re.compile(r"[a-z0-9]+(\.[a-z0-9]+)*")


def personal_prefix(user: str) -> str:
    """The prefix of one person's Preview Environment schemas, from their user name.

    `priya.sharma@acme.com` is `u_priya_sharma__`. Any other character becomes `_` too, and
    then a short hash of the whole name keeps `priya_sharma` apart from `priya.sharma`.
    """
    local = user.split("@")[0].lower()
    cleaned = re.sub(r"[^a-z0-9]+", "_", local).strip("_") or "user"
    if not PLAIN_USER.fullmatch(local):
        cleaned += "_" + hashlib.sha256(user.lower().encode()).hexdigest()[:6]
    return f"{PERSONAL}{cleaned}__"


def pull_request_prefix(number: int) -> str:
    """The prefix of one pull request's Preview Environment schemas: `pr42__`."""
    return f"{PULL_REQUEST}{number}__"


def preview_schemas(platform: Platform, prefix: str) -> dict[str, tuple[str, str]]:
    """Each Source System or Domain's catalog and schema for each of its Layers in a Preview
    Environment, by `<system or domain>_<layer>`.

    The catalogs are the Development Environment's, and each schema is its own with `prefix`.
    """
    found = {}
    for system_or_domain, layer in platform.pairings:
        catalog, schema = real_names(
            platform.naming.style, platform.development_environment, system_or_domain, layer
        )
        found[f"{system_or_domain}_{layer}".lower()] = (catalog, f"{prefix}{schema}")
    return found


def preview_settings(project: Project, prefix: str) -> dict[str, str]:
    """The value of every placeholder in a Preview Environment.

    It is the Development Environment's, with each schema prefixed, so a Source reads the files
    that land in dev.
    """
    values = settings(project, project.platform.development_environment)
    return {
        key: f"{prefix}{value}" if key.startswith("schema_") else value
        for key, value in values.items()
    }


def platform_objects(
    platform: Platform, envs: Iterable[str] | None = None
) -> tuple[list[str], list[str]]:
    """Every catalog, and every schema as `catalog.schema`, the project's tables need in `envs`,
    by default every Environment, in Environment order, then each Source System's and each
    Domain's, Layer by Layer."""
    catalogs: dict[str, None] = {}
    schemas: dict[str, None] = {}
    for env in platform.hosts if envs is None else envs:
        for system_or_domain, layer in platform.pairings:
            catalog, schema = real_names(platform.naming.style, env, system_or_domain, layer)
            catalogs[catalog] = None
            schemas[f"{catalog}.{schema}"] = None
    return list(catalogs), list(schemas)


def table_named(
    platform: Platform, written: tuple[str, ...], style: str | None = None
) -> Table | None:
    """The table a Logical Name in `style`, by default the project's, names, if it names one.

    The Source System or Domain and the Layer are found by lookup, not by splitting the name:
    every pairing's Logical Name is built the one way, and each pairing's real names are unique.
    """
    style = style or platform.naming.style
    *prefix, entity = (part.lower() for part in written)
    for system_or_domain, layer in platform.pairings:
        if tuple(prefix) == logical_prefix(style, system_or_domain, layer):
            return Table(system_or_domain, layer, entity)
    return None


def other_styles(platform: Platform) -> list[str]:
    """Every Naming Style but the project's, in the order `nsx init` offers them."""
    return [style for style in NAMING_STYLES if style != platform.naming.style]


def without_environment(platform: Platform, written: tuple[str, ...]) -> tuple[str, ...] | None:
    """A real table name's Environment, and its Logical Name, read whether or not its parts are
    declared: `prod_silver.square.orders` is `prod` and `silver.square.orders` under
    `layer-catalogs`.

    Only the three-part styles put the Environment in front of a declared name, so this reads
    their first part as `<env>_<layer, Source System or Domain>`: a declared Environment at its
    start, or else a declared one of the others at its end, the longest that matches.
    """
    catalog, _ = NAMING_STYLES[platform.naming.style]
    after_env = catalog.removeprefix("{env}_")
    if len(written) != 3 or after_env == catalog:
        return None
    layers = (*platform.source_layers, *platform.model_layers)
    declared = (
        (*platform.systems, *platform.domains) if after_env == "{system_or_domain}" else layers
    )
    first, *rest = (part.lower() for part in written)
    for env in sorted((env.lower() for env in platform.hosts), key=len, reverse=True):
        name = first.removeprefix(f"{env}_")
        if name != first and name:
            return (env, name, *rest)
    for name in sorted((name.lower() for name in declared), key=len, reverse=True):
        env = first.removesuffix(f"_{name}")
        if env != first and env:
            return (env, name, *rest)
    return None


def table_for_real_name(project: Project, written: tuple[str, ...]) -> Table | None:
    """The table behind a real table name in any Environment, if it is one."""
    if len(written) != 3:
        return None
    platform = project.platform
    catalog_written, schema_written, entity = (part.lower() for part in written)
    for env in platform.hosts:
        values = settings(project, env)
        for system_or_domain, layer in platform.pairings:
            catalog = values[catalog_setting(system_or_domain, layer)].lower()
            schema = values[schema_setting(system_or_domain, layer)].lower()
            if (catalog_written, schema_written) == (catalog, schema):
                return Table(system_or_domain, layer, entity)
    return None


def resolve(generated: str, project: Project, env: str) -> str:
    """Generated code with its placeholders replaced by one Environment's real names.

    `${word}` that names no setting is the author's own text, so it stays as written.
    """
    values = settings(project, env)
    return PLACEHOLDER.sub(lambda match: values.get(match.group(1), match.group(0)), generated)


def _path_setting(source: Source) -> str:
    # The double underscore keeps `square` + `eu_orders` apart from `square_eu` + `orders`.
    return f"path_{source.system}__{source.name}"
