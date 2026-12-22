"""What every Kind's models share."""

from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PrivateAttr
from pydantic_core import PydanticCustomError

STRICT = ConfigDict(extra="forbid", frozen=True, strict=True)

# Nimblestax writes table, column and catalog names into SQL unquoted, so each must be an
# identifier.
IDENTIFIER = r"^[A-Za-z_][A-Za-z0-9_]*$"
Identifier = Annotated[str, Field(pattern=IDENTIFIER)]

# A config file may end in either, as YAML tools accept both.
CONFIG_SUFFIXES = (".yaml", ".yml")


def config_files(folder: Path) -> list[Path]:
    """Every config file in a folder, `.yaml` or `.yml`, in name order."""
    return sorted(file for file in folder.glob("*") if file.suffix in CONFIG_SUFFIXES)


def _exact_integer(value: Any) -> Any:
    # Strict mode still lets `true` through for an integer `Literal`, because `True == 1` in Python.
    if type(value) is not int:
        raise PydanticCustomError("int_type", "Input should be a valid integer")
    return value


ExactInteger = BeforeValidator(_exact_integer)


def unique[T](values: list[T], what: str) -> list[T]:
    repeated = sorted({str(value) for value in values if values.count(value) > 1})
    if repeated:
        raise PydanticCustomError(
            "unique_items",
            "Each {what} may appear once: {repeated}",
            {"what": what, "repeated": repeated},
        )
    return values


class InFolder(BaseModel):
    """A file in a Source System's or a Domain's folder. Which one, and its name, come from where
    it is, not its fields."""

    model_config = STRICT

    _config_file: Path = PrivateAttr()
    _kind_folder: Path = PrivateAttr()

    def at(self, config_file: Path, kind_folder: Path) -> Self:
        """This file, read from `config_file` somewhere under `<kind_folder>/`, which is in
        `systems/<system>/` or `domains/<domain>/`."""
        located = self.model_copy()
        located._config_file = config_file
        located._kind_folder = kind_folder
        return located

    @property
    def config_file(self) -> Path:
        return self._config_file

    @property
    def folders(self) -> tuple[str, ...]:
        """The folders between the Kind's folder and this file, outermost first."""
        return self._config_file.parent.relative_to(self._kind_folder).parts

    @property
    def name(self) -> str:
        return self._config_file.stem


class InSystem(InFolder):
    """A file in a Source System's folder, `systems/<system>/`."""

    @property
    def system(self) -> str:
        return self._kind_folder.parent.name


class InDomain(InFolder):
    """A file in a Domain's folder, `domains/<domain>/`."""

    @property
    def domain(self) -> str:
        return self._kind_folder.parent.name
