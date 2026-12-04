"""A shape is the JSON Schema of a value that one build writes and another build reads.

Data outlives code, so a build reads values that a later build wrote. A read from storage keeps
what it does not know. It keeps a key that its model does not name. `Open` reads a value that an
enum does not hold as `Unknown`, and `OpenUnion` reads a variant whose tag it does not know as
`UnknownVariant`. A dump writes each one back unchanged. Only a read from storage makes one: a
request, an ask for a job and code still refuse a value that they do not know. Code can pass on
an `Unknown` or `UnknownVariant` that it read. A published schema marks an open enum or union with
`x-open`. `docs/adr/template/0036`.
"""

from dataclasses import dataclass
from functools import cache
from importlib import import_module
from typing import Annotated, Any, Final, TypeGuard, TypeVar, final, get_args, overload

from pydantic import (
    BaseModel,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    JsonValue,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

FROM_STORAGE: Final = "from storage"
"""The validation context of a value that this build reads from its own storage."""

OPEN: Final = "x-open"
"""The keyword that marks, in a published schema, an enum or a union whose reader keeps a value it
does not know."""


@final
@dataclass(frozen=True)
class Unknown:
    """A value of an open enum that this build does not know, because a later build wrote it. A
    dump writes `value` back unchanged."""

    value: str


@final
@dataclass(frozen=True)
class UnknownVariant:
    """A variant of an open union whose tag this build does not know, because a later build wrote
    it. `stored` is the object as it was stored, and a dump writes it back unchanged."""

    stored: dict[str, JsonValue]


class UnopenableType(TypeError):
    """`Open` or `OpenUnion` names no type, or more than one."""


@final
class _Opened:
    def __init__(self, unknown: type[Unknown | UnknownVariant]) -> None:
        self._unknown = unknown

    def __get_pydantic_core_schema__(
        self, source: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        known = [held for held in get_args(source) if held is not self._unknown]
        if len(known) != 1:
            raise UnopenableType(f"{self._unknown.__name__} opens one type, and was given {known}")
        schema = handler.generate_schema(known[0])
        return core_schema.with_info_wrap_validator_function(
            self._read,
            schema,
            serialization=core_schema.wrap_serializer_function_ser_schema(_written, schema=schema),
        )

    def _read(
        self, value: object, validate: ValidatorFunctionWrapHandler, info: ValidationInfo
    ) -> object:
        if isinstance(value, self._unknown):
            return value
        try:
            return validate(value)
        except ValidationError as refused:
            if info.context != FROM_STORAGE:
                raise
            if self._unknown is Unknown and isinstance(value, str):
                return Unknown(value)
            if self._unknown is UnknownVariant and _untagged(value, refused):
                return UnknownVariant(value)
            raise

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {**handler(schema), OPEN: True}


def _untagged(value: object, refused: ValidationError) -> TypeGuard[dict[str, JsonValue]]:
    return isinstance(value, dict) and all(
        error["type"] == "union_tag_invalid" and error["loc"] == () for error in refused.errors()
    )


def _written(value: object, write: SerializerFunctionWrapHandler) -> object:
    if isinstance(value, Unknown):
        return value.value
    if isinstance(value, UnknownVariant):
        return value.stored
    return write(value)


_E = TypeVar("_E")
_U = TypeVar("_U")

Open = Annotated[_E | Unknown, _Opened(Unknown)]
"""A stored enum that a later build may add a value to: `Open[E]` reads a string that `E` does not
hold, from storage, as `Unknown`. A `match` on it handles `Unknown`, and most leave the item
alone: a later build owns it."""

OpenUnion = Annotated[_U | UnknownVariant, _Opened(UnknownVariant)]
"""A stored union that a later build may add a variant to. `OpenUnion[U]` names a union with a
discriminator, and reads an object whose tag `U` does not name, from storage, as
`UnknownVariant`. An object with no tag, or a known tag and a body that its variant refuses, still
raises `ValidationError`."""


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
    are other models that read part of it, as a `SELECT` of some columns does.

    `read` and `read_json` are the one way this build reads from storage. A read keeps a key that
    a model does not name, even a model with `extra="forbid"`, and accepts `Unknown` and
    `UnknownVariant`. A model with `extra="allow"` writes such a key back in its dump, and any other
    model leaves it out. A read of a location that `LOCATED_IN` does not declare raises
    `UndeclaredLocation`, and a read as a model it does not declare raises `UndeclaredReader`.
    """

    @overload
    def __init__(
        self,
        name: str,
        writer: type[T],
        *,
        read_as: tuple[type[BaseModel], ...] = (),
    ) -> None: ...

    @overload
    def __init__(
        self: "Location[Any]",
        name: str,
        writer: object,
        *,
        read_as: tuple[type[BaseModel], ...] = (),
    ) -> None: ...

    def __init__(
        self,
        name: str,
        writer: object,
        *,
        read_as: tuple[type[BaseModel], ...] = (),
    ) -> None:
        self.name = name
        self.writer = writer
        self.read_as = read_as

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
            value, context=FROM_STORAGE, extra="allow"
        )

    @overload
    def read_json(self, text: str | bytes) -> T: ...

    @overload
    def read_json[P](self, text: str | bytes, *, as_: type[P]) -> P: ...

    def read_json(self, text: str | bytes, *, as_: object = None) -> Any:
        """`text`, JSON read from here, as `read` reads a value."""
        return _adapter(self._reader(as_)).validate_json(text, context=FROM_STORAGE, extra="allow")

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
