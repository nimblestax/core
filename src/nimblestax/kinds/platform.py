"""The Platform Contract: `nimblestax.platform.yaml`."""

import re
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from nimblestax import names
from nimblestax.kinds.base import IDENTIFIER, STRICT, ExactInteger, Identifier, unique

FILE_NAME = "nimblestax.platform.yaml"
KIND = "platform"

# The reserved Domain that holds what every Domain reads, such as conformed dimensions.
SHARED_DOMAIN = "shared"


# The bundle target Preview Environments deploy through, so no Environment can take its name.
PREVIEW = "preview"

Role = Literal["development", "production"]
DEVELOPMENT: Role = "development"
PRODUCTION: Role = "production"


class Schedule(BaseModel):
    """When the Environment's Job runs on its own, besides on each deploy."""

    model_config = STRICT

    cron: str = Field(
        min_length=1,
        description="A Quartz cron expression, such as `0 0 6 * * ?` for 6am every day.",
    )
    timezone: str = Field(
        default="UTC",
        min_length=1,
        description="The time zone `cron` is read in, such as `Australia/Sydney`.",
    )
    paused: bool | None = Field(
        default=None,
        description="Whether the schedule is paused. Left out, it runs in the Production"
        " Environment and is paused everywhere else.",
    )


class Environment(BaseModel):
    """One Environment's settings."""

    model_config = STRICT

    host: str | None = Field(
        default=None,
        description="Workspace URL. Required on the Development Environment; every other"
        " Environment uses its host unless it sets its own.",
    )
    role: Role | None = Field(
        default=None,
        description="What Nimblestax uses the Environment for. Exactly one Environment is"
        " `development`, the one people work in: commands that read use it by default, and"
        " every Environment without a `host` uses its host. At most one is `production`, the one"
        " kept isolated: schedules run in it by default. Any other Environment is a stage, in"
        " the order CI runs them.",
    )
    default: bool = Field(
        default=False,
        description="Whether commands that read use this Environment when `--env` is left out."
        " At most one Environment sets it; with none, the Development Environment is the"
        " default. `nsx deploy` always needs `--env`.",
    )
    schedule: Schedule | None = Field(
        default=None,
        description="When the Environment's Job runs on its own. Left out, it runs only on"
        " each deploy.",
    )
    warehouse: str | None = Field(
        default=None,
        min_length=1,
        description="The ID of the SQL warehouse `nsx test` runs Tests on. Read from the"
        " Development Environment, whose workspace holds every Preview Environment. Left out,"
        " Nimblestax uses the only warehouse you can see there.",
    )


def _one_default(environments: dict[str, Environment]) -> None:
    defaults = [env for env, settings in environments.items() if settings.default]
    if len(defaults) > 1:
        raise PydanticCustomError(
            "NSX123",
            "{defaults} each set `default: true`, and only one Environment can be the default.",
            {
                "defaults": " and ".join(defaults),
                "fix": "Keep `default: true` on one Environment and remove it from the others.",
            },
        )


def _checked(environments: dict[str, Environment]) -> dict[str, Environment]:
    """Each name is an identifier, each role is held once, and the Development Environment
    exists and has a host."""
    # An Environment's name goes into its catalogs, which Nimblestax writes into SQL unquoted.
    for env in environments:
        if not re.fullmatch(IDENTIFIER, env):
            raise PydanticCustomError(
                "NSX132",
                "The Environment `{env}` isn't an identifier, and its name goes into its"
                " catalogs.",
                {
                    "env": env,
                    "fix": "Rename the Environment to letters, digits and underscores, starting"
                    " with a letter or underscore, such as `prd` or `test_2`.",
                },
            )
    if PREVIEW in environments:
        raise PydanticCustomError(
            "NSX133",
            "An Environment is named `preview`, which is the bundle target every Preview"
            " Environment deploys through.",
            {"fix": "Rename the Environment, such as to `staging`."},
        )
    for role in (DEVELOPMENT, PRODUCTION):
        holders = [env for env, settings in environments.items() if settings.role == role]
        if len(holders) > 1:
            raise PydanticCustomError(
                "NSX131",
                "{holders} each set `role: {role}`, and only one Environment can hold a role.",
                {
                    "holders": " and ".join(holders),
                    "role": role,
                    "fix": f"Keep `role: {role}` on one Environment and remove it from the"
                    " others.",
                },
            )
    development = [env for env, settings in environments.items() if settings.role == DEVELOPMENT]
    if not development:
        raise PydanticCustomError(
            "NSX130",
            "No Environment sets `role: development`, and every project has one Development"
            " Environment.",
            {
                "fix": "Add `role: development` to the Environment people develop in, such as"
                " `dev`."
            },
        )
    [env] = development
    if environments[env].host is None:
        raise PydanticCustomError(
            "NSX122",
            "The Development Environment, {env}, has no `host`, and every other Environment"
            " uses its host unless it sets its own.",
            {
                "env": env,
                "fix": f"Add `host` under `environments.{env}`, set to its workspace URL.",
            },
        )
    _one_default(environments)
    return environments


# The source Layers are fixed: every Source makes one table in each.
SOURCE_LAYERS = ("bronze", "silver")

# The values of `names.NAMING_STYLES`, which holds each style's patterns.
NamingStyle = Literal["system-and-domain-catalogs", "layer-catalogs", "environment-catalogs"]


def _described(style: str) -> str:
    """What a style does to one table."""
    logical, real = names.example(style)
    return f"`{logical}` is `{real}` in prod"


def _choices(json_schema: dict[str, Any]) -> None:
    """Each style as its own choice with a description, so editors explain it as they complete."""
    json_schema.pop("enum", None)
    json_schema.pop("type", None)
    json_schema["oneOf"] = [
        {"const": style, "description": f"The sales Domain's silver orders: {_described(style)}."}
        for style in names.NAMING_STYLES
    ]


def _style_description() -> str:
    listed = "; ".join(f"under `{style}`, {_described(style)}" for style in names.NAMING_STYLES)
    return f"Where tables live, and so how a Logical Name is written: {listed}."


class ModelLayers(BaseModel):
    """The model Layers. The source Layers are always bronze and silver."""

    model_config = STRICT

    models: list[Identifier] = Field(
        min_length=1,
        description="One or more model Layers, in any order. Each is a folder under `models/`.",
    )

    @field_validator("models")
    @classmethod
    def _models_are_not_source_layers(cls, models: list[str]) -> list[str]:
        # Catalog and schema names ignore case, so `Silver` would be silver's schema.
        taken = [layer for layer in models if layer.lower() in SOURCE_LAYERS]
        if taken:
            raise PydanticCustomError(
                "NSX126",
                "`naming.layers.models` names {taken}, which is a source Layer. Sources fill"
                " bronze and silver, and Gold Models fill only model Layers.",
                {
                    "taken": " and ".join(taken),
                    "fix": "Rename the model Layer, such as to `gold` or `marts`, and rename its"
                    " folder under `models/` to match.",
                },
            )
        return unique(models, "model Layer")


class Naming(BaseModel):
    """How Logical Names map to real catalogs and schemas."""

    model_config = STRICT

    style: NamingStyle = Field(description=_style_description(), json_schema_extra=_choices)
    layers: ModelLayers = Field(description="The model Layers.")

    @model_validator(mode="before")
    @classmethod
    def _no_patterns(cls, naming: Any) -> Any:
        return _no_patterns(naming)


def _no_patterns(naming: Any) -> Any:
    if isinstance(naming, dict) and ("catalog" in naming or "schema" in naming):
        raise PydanticCustomError(
            "NSX124",
            "`naming` sets `catalog` and `schema` patterns, and it takes only a Naming Style.",
            {
                "fix": "Replace `catalog` and `schema` with `style`, set to"
                f" {_style_list()}. Custom patterns aren't supported yet."
            },
        )
    return naming


def _style_list() -> str:
    *first, last = (f"`{style}`" for style in names.NAMING_STYLES)
    return f"{', '.join(first)} or {last}"


class TestSettings(BaseModel):
    """Settings for `nsx test`."""

    model_config = ConfigDict(**STRICT, title="Test settings")

    concurrency: int = Field(
        default=4,
        ge=1,
        le=64,
        description="How many Tests run at once on the SQL warehouse. `1` runs them one after"
        " another. A small warehouse queues what it can't run, so more than it handles only"
        " waits.",
    )


class Platform(BaseModel):
    """The shared facts about a project's platform."""

    model_config = ConfigDict(**STRICT, title="Nimblestax Platform Contract")

    kind: Literal["platform"] = Field(description="The Kind of this file.")
    version: Annotated[Literal[1], ExactInteger] = Field(
        description="The schema version of this Kind."
    )
    name: str = Field(min_length=1, description="The project's name.")
    environments: dict[str, Environment] = Field(
        min_length=1, description="Settings per Environment."
    )
    naming: Naming = Field(description="The Naming Style, and the model Layers.")
    systems: list[Identifier] = Field(
        default=[],
        json_schema_extra={"uniqueItems": True},
        description="The Source Systems, one folder each under `systems/`. Each holds Sources,"
        " which land in its bronze and silver.",
    )
    domains: list[Identifier] = Field(
        json_schema_extra={"uniqueItems": True},
        description="The Domains, one folder each under `domains/`. Each holds Gold Models and"
        " Seeds, in the model Layers.",
    )
    developers: str | None = Field(
        default=None,
        min_length=1,
        description="The group whose members deploy their own Preview Environments into the"
        " Development Environment's catalogs. `nsx validate --platform` checks it holds `USE"
        " CATALOG`, `USE SCHEMA`, `CREATE SCHEMA` and `READ VOLUME` on them. Left out, nothing"
        " is checked.",
    )
    tests: TestSettings = Field(
        default_factory=TestSettings,
        description="How `nsx test` runs Tests on a Preview Environment.",
    )

    @field_validator("environments")
    @classmethod
    def _roles_are_held(cls, environments: dict[str, Environment]) -> dict[str, Environment]:
        return _checked(environments)

    @field_validator("systems")
    @classmethod
    def _systems_are_unique(cls, systems: list[str]) -> list[str]:
        return unique(systems, "Source System")

    @field_validator("domains")
    @classmethod
    def _domains_are_unique(cls, domains: list[str]) -> list[str]:
        return unique(domains, "Domain")

    @model_validator(mode="after")
    def _domains_are_not_layers(self) -> "Platform":
        # A Logical Name is decoded by looking its parts up among the Domains and Layers, so a
        # name that is both could make one written name mean two tables. Catalog and schema
        # names ignore case, so `Gold` would be gold's.
        layers = {layer.lower(): layer for layer in (*self.source_layers, *self.model_layers)}
        clashes = {d: layers[d.lower()] for d in self.domains if d.lower() in layers}
        if not clashes:
            return self
        if len(clashes) == 1:
            [(domain, layer)] = clashes.items()
            clash = f"`{domain}` is the {layer} Layer, so it can't also be a Domain."
        else:
            clash = f"{_listed(clashes)} are Layers, so they can't also be Domains."
        raise PydanticCustomError(
            "NSX134",
            "{clash} A Logical Name finds its Domain and Layer by name, so one written name"
            " could mean two tables.",
            {
                "clash": clash,
                "fix": _rename_domains_or_model_layers(
                    list(clashes), any(layer in self.model_layers for layer in clashes.values())
                ),
            },
        )

    def _holder(self, role: Role) -> str | None:
        return next((env for env, s in self.environments.items() if s.role == role), None)

    @property
    def development_environment(self) -> str:
        """The one Environment with `role: development`, which `_roles_are_held` checks."""
        return self._holder(DEVELOPMENT) or ""

    @property
    def production_environment(self) -> str | None:
        """The Environment with `role: production`, if there is one."""
        return self._holder(PRODUCTION)

    @property
    def hosts(self) -> dict[str, str]:
        """Each Environment's workspace URL. One with no `host` uses the Development
        Environment's."""
        # Never empty: `_roles_are_held` checks it.
        development = self.environments[self.development_environment].host or ""
        return {env: settings.host or development for env, settings in self.environments.items()}

    @property
    def default_environment(self) -> str:
        """What commands that read use when `--env` is left out."""
        marked = [env for env, settings in self.environments.items() if settings.default]
        return marked[0] if marked else self.development_environment

    @property
    def source_layers(self) -> tuple[str, str]:
        return SOURCE_LAYERS

    @property
    def model_layers(self) -> tuple[str, ...]:
        return tuple(self.naming.layers.models)

    @property
    def seed_layer(self) -> str:
        """The model Layer every Seed lands in: the first by name, so it stays the same however
        the list is ordered."""
        return min(self.model_layers)

    @property
    def pairings(self) -> tuple[tuple[str, str], ...]:
        """Each Source System or Domain with each Layer it has, which is each schema its tables
        need: a Source System has the source Layers, and a Domain the model Layers."""
        return (
            *((system, layer) for system in self.systems for layer in self.source_layers),
            *((domain, layer) for domain in self.domains for layer in self.model_layers),
        )


def _listed(domains: dict[str, str]) -> str:
    *first, last = (f"`{domain}`" for domain in domains)
    return f"{', '.join(first)} and {last}"


def _rename_domains_or_model_layers(domains: list[str], model_layer: bool) -> str:
    example = f"such as to `{domains[0]}_domain`"
    if len(domains) == 1:
        fix = f"Rename the Domain, {example}, and its folder under `domains/`"
        instead = ", or rename the model Layer in `naming.layers.models`"
    else:
        fix = f"Rename each of these Domains, {example}, and its folder under `domains/`"
        instead = ". Where a name is a model Layer's, you can rename that Layer in"
        instead += " `naming.layers.models` instead,"
    # Source Layers are fixed, so only a model Layer can be renamed instead.
    if model_layer:
        return f"{fix}{instead} and its folder under each Domain's `models/`."
    return f"{fix}."


VERSIONS: dict[int, type[BaseModel]] = {1: Platform}

# `UPGRADES[n]` turns version n into version n + 1. Until the launch, a breaking change edits
# version 1 in place. After it, a new version adds its model to `VERSIONS`, points `Platform`
# at it, and adds one step here. A step that can't upgrade a file raises a `PydanticCustomError`
# whose type is the Rule it breaks, with the fix in its context.
UPGRADES: dict[int, Callable[[Any], BaseModel]] = {}
