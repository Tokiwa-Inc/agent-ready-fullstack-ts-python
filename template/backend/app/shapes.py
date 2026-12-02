"""A shape is the JSON Schema of a value that one build writes and another build reads.

A release that adds a value to a shape reads it first and writes it later. `ReadOnly` names the
values that this build reads and does not write. A model refuses each of them, unless a
`Location` reads it from storage. The schema a model publishes for validation leaves them out, because a
request must not send one. The schema it publishes for serialization keeps them, because a
response can carry one that the build read. Both name them under `x-read-only`. `read_first` and
`written` turn either into the schema that this build reads, and the one that it writes.
`docs/adr/template/0035`.
"""

from enum import Enum
from functools import cache
from importlib import import_module
from typing import Any, Final, Literal, final, overload

from pydantic import (
    BaseModel,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    TypeAdapter,
    ValidationInfo,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

FROM_STORAGE: Final = "from storage"
"""The validation context of a value that this build reads from its own storage."""

READ_ONLY: Final = "x-read-only"
"""The keyword that names, in a published schema, the values that it leaves out."""


class UnheldValue(TypeError):
    """`ReadOnly` names a value that the type it annotates does not hold."""


@final
class ReadOnly:
    """Annotates a type: `values` are values of it that this build reads and does not write.

    Validation outside a read of a `Location` raises `ValidationError` on each of them. The validation schema
    leaves them out, and the serialization schema keeps them. Building either raises `UnheldValue`
    when the type does not hold one.
    """

    def __init__(self, *values: object) -> None:
        self.values = tuple(value.value if isinstance(value, Enum) else value for value in values)

    def __get_pydantic_core_schema__(
        self, source: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.with_info_after_validator_function(self._written, handler(source))

    def _written(self, value: object, info: ValidationInfo) -> object:
        held = value.value if isinstance(value, Enum) else value
        if held in self.values and info.context != FROM_STORAGE:
            raise ValueError(f"{held!r} is read only: this build reads it from storage only")
        return value

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        if not self.values:
            return handler(schema)
        published = dict(handler.resolve_ref_schema(handler(schema)))
        held = [published.pop("const")] if "const" in published else published.pop("enum", [])
        unheld = [value for value in self.values if value not in held]
        if unheld:
            raise UnheldValue(f"ReadOnly names {unheld}, and the type holds only {held}")
        if handler.mode == "validation":
            held = [value for value in held if value not in self.values]
        kept = {"enum": held} if held else {"not": {}}
        return {**published, **kept, READ_ONLY: list(self.values)}


Extra = Literal["ignore", "allow"]
"""How a read from storage treats a field that a closed model does not name."""


LOCATED_IN: Final = ("app.store.locations", "app.locations")
"""The only modules that may declare a `Location`: the template's, and the project's. Each may
name, in `INCLUDES`, modules whose locations count as its own: a module that a generator writes."""

INCLUDES: Final = "INCLUDES"
"""The name of the tuple of modules, in a module of `LOCATED_IN`, whose locations count too."""


class UndeclaredLocation(LookupError):
    """A `Location` read, or was built, outside the modules in `LOCATED_IN`, or shares its name
    with another."""


class UndeclaredReader(LookupError):
    """A read names a model that its `Location` does not declare."""


@final
class Location[T]:
    """A place where one build writes a value and another build reads it.

    `name` is a table, for a row that a model reads column by column; a column, as
    `table.column`, for one JSON value; or a name with a colon, for a value outside the database,
    such as `config:devcontainer`. `writer` is the type that this build writes there. `read_as`
    are other models that read part of it, as a `SELECT` of some columns does. With `extra`, a
    read accepts a field that a closed model does not name, as `extra` says. A closed model then
    leaves that field out of its dump, so a write of the value back loses it.

    `read` and `read_json` are the one way this build reads from storage, so a read accepts each
    value that `ReadOnly` names. A read of a location that `LOCATED_IN` does not declare raises
    `UndeclaredLocation`, and a read as a model it does not declare raises `UndeclaredReader`.
    """

    @overload
    def __init__(
        self,
        name: str,
        writer: type[T],
        *,
        read_as: tuple[type[BaseModel], ...] = (),
        extra: Extra | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self: "Location[Any]",
        name: str,
        writer: object,
        *,
        read_as: tuple[type[BaseModel], ...] = (),
        extra: Extra | None = None,
    ) -> None: ...

    def __init__(
        self,
        name: str,
        writer: object,
        *,
        read_as: tuple[type[BaseModel], ...] = (),
        extra: Extra | None = None,
    ) -> None:
        self.name = name
        self.writer = writer
        self.read_as = read_as
        self.extra: Extra | None = extra

    @property
    def is_a_table(self) -> bool:
        """Whether a row of a table is read here, one column to one field."""
        return "." not in self.name and ":" not in self.name

    @overload
    def read(self, value: object) -> T: ...

    @overload
    def read[P](self, value: object, *, as_: type[P]) -> P: ...

    def read(self, value: object, *, as_: object = None) -> Any:
        """`value`, read from here, as the writer's type or as `as_`. Raises `ValidationError` on a
        value that the type does not read."""
        return _adapter(self._reader(as_)).validate_python(
            value, context=FROM_STORAGE, extra=self.extra
        )

    @overload
    def read_json(self, text: str | bytes) -> T: ...

    @overload
    def read_json[P](self, text: str | bytes, *, as_: type[P]) -> P: ...

    def read_json(self, text: str | bytes, *, as_: object = None) -> Any:
        """`text`, JSON read from here, as `read` reads a value."""
        return _adapter(self._reader(as_)).validate_json(
            text, context=FROM_STORAGE, extra=self.extra
        )

    def _reader(self, as_: object) -> object:
        if located().get(self.name) is not self:
            raise UndeclaredLocation(
                f"{self.name!r} is read, and no module in {LOCATED_IN} declares it. Declare it "
                f"in app/locations.py."
            )
        if as_ is None or as_ is self.writer:
            return self.writer
        if not any(as_ is reader for reader in self.read_as):
            raise UndeclaredReader(f"{self.name!r} declares no reader {as_!r}. Name it in read_as.")
        return as_


@cache
def located() -> dict[str, Location[Any]]:
    """Each `Location` that a module in `LOCATED_IN` declares, or a module in its `INCLUDES`, by
    name. Raises `UndeclaredLocation` when two share a name."""
    found: dict[str, Location[Any]] = {}
    for name in LOCATED_IN:
        module = import_module(name)
        for declaring in (module, *vars(module).get(INCLUDES, ())):
            for held in vars(declaring).values():
                if isinstance(held, Location) and found.setdefault(held.name, held) is not held:
                    raise UndeclaredLocation(f"two locations are named {held.name!r}")
    return found


_ADAPTERS: dict[int, tuple[object, TypeAdapter[Any]]] = {}


def _adapter(shape: object) -> TypeAdapter[Any]:
    held = _ADAPTERS.get(id(shape))
    if held is None or held[0] is not shape:
        held = (shape, TypeAdapter(shape))
        _ADAPTERS[id(shape)] = held
    return held[1]


def read_first(schema: JsonSchemaValue) -> JsonSchemaValue:
    """`schema`, a published schema, with each value that `ReadOnly` names: the schema of what this
    build reads."""
    return _projected(schema, writing=False)


def written(schema: JsonSchemaValue) -> JsonSchemaValue:
    """`schema`, a published schema, without any value that `ReadOnly` names: the schema of what
    this build writes. A node left with no value is `{"not": {}}`."""
    return _projected(schema, writing=True)


def _projected(node: Any, *, writing: bool) -> Any:
    if isinstance(node, list):
        return [_projected(item, writing=writing) for item in node]
    if not isinstance(node, dict):
        return node
    if READ_ONLY not in node:
        return {key: _projected(value, writing=writing) for key, value in node.items()}
    read_only = node[READ_ONLY]
    kept = {key: value for key, value in node.items() if key not in (READ_ONLY, "not", "enum")}
    held = [value for value in node.get("enum", []) if value not in read_only]
    if not writing:
        return {**kept, "enum": [*held, *read_only]}
    return {**kept, "enum": held} if held else {**kept, "not": {}}
