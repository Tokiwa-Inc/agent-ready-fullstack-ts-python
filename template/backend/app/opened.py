"""Open enums and unions: a read from storage keeps a value that a later build wrote.

`Open` reads a value that an enum does not hold as `Unknown`, and `OpenUnion` reads a variant
whose tag it does not know as `UnknownVariant`. A dump writes each one back unchanged. Only a read
whose validation context is a `StorageRead` makes one: a request, an ask for a job and code still
refuse a value that they do not know. Code can pass on an `Unknown` or `UnknownVariant` that it
read. A published schema marks an open enum or union with `x-open`. This module imports no other
module of the app, so `app/models/` can use it. `docs/adr/template/0036`.
"""

from dataclasses import dataclass, field
from functools import partial
from typing import Annotated, Any, Final, Literal, TypeGuard, TypeVar, final, get_args

from pydantic import (
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    JsonValue,
    SerializerFunctionWrapHandler,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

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


@final
@dataclass(frozen=True)
class Kept:
    """One value that a read from storage kept: a `value` of an open enum, or a `variant` of an
    open union. `field` names where it was read, and `known` the type that refused it."""

    kind: Literal["value", "variant"]
    field: str | None
    known: str


@final
@dataclass
class StorageRead:
    """The validation context of one read from this build's own storage. It is the only context in
    which an open type reads a value that it does not know, and `kept` collects each one, so the
    reader can report it."""

    kept: list[Kept] = field(default_factory=list[Kept])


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
            partial(self._read, getattr(known[0], "__name__", repr(known[0]))),
            schema,
            serialization=core_schema.wrap_serializer_function_ser_schema(_written, schema=schema),
        )

    def _read(
        self,
        known: str,
        value: object,
        validate: ValidatorFunctionWrapHandler,
        info: ValidationInfo,
    ) -> object:
        if isinstance(value, self._unknown):
            return value
        try:
            return validate(value)
        except ValidationError as refused:
            read = info.context
            if not isinstance(read, StorageRead):
                raise
            if self._unknown is Unknown and isinstance(value, str):
                read.kept.append(Kept("value", info.field_name, known))
                return Unknown(value)
            if self._unknown is UnknownVariant and _untagged(value, refused):
                read.kept.append(Kept("variant", info.field_name, known))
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
hold, from storage, as `Unknown`. A later build owns an item in such a value, so a write that moves
an item names the values it moves from, and refuses the rest."""

OpenUnion = Annotated[_U | UnknownVariant, _Opened(UnknownVariant)]
"""A stored union that a later build may add a variant to. `OpenUnion[U]` names a union with a
discriminator, and reads an object whose tag `U` does not name, from storage, as
`UnknownVariant`. An object with no tag, or a known tag and a body that its variant refuses, still
raises `ValidationError`."""
