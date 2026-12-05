"""Open enums and unions: a read from storage keeps a value that a later build wrote.

`Open` reads a value that an enum does not hold as `Unknown`, and `OpenUnion` reads a variant
whose tag it does not know as `UnknownVariant`. A dump writes each one back unchanged. Only a read
whose validation context is `FROM_STORAGE` makes one: a request, an ask for a job and code still
refuse a value that they do not know. Code can pass on an `Unknown` or `UnknownVariant` that it
read. A published schema marks an open enum or union with `x-open`, and admits any string of at
most `UNKNOWN_MAX` characters for an open enum. This module imports no other module of the app,
so `app/models/` can use it. `docs/adr/template/0036`.
"""

from dataclasses import dataclass
from typing import Annotated, Any, Final, TypeGuard, TypeVar, final, get_args

from pydantic import (
    Discriminator,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    JsonValue,
    SerializerFunctionWrapHandler,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
)
from pydantic.fields import FieldInfo
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

FROM_STORAGE: Final = "from storage"
"""The validation context of a read from this build's own storage: the only context in which an
open type reads a value that it does not know."""

OPEN: Final = "x-open"
"""The keyword that marks, in a published schema, an enum or a union whose reader keeps a value it
does not know."""

UNKNOWN: Final = "x-unknown"
"""The keyword that marks, in a published schema, the branch of an open enum that admits a value
this build does not know."""

UNKNOWN_MAX: Final = 256
"""The most characters that the branch of an open enum that admits a value this build does not
know holds, in a published schema, so an answer that carries an open enum has a largest size. A
read from storage keeps a longer value, as it keeps a string stored before its bound, and the
response guard reports an answer over its limit. `docs/adr/template/0028`."""

NOT_HELD: Final = "value_not_held"
"""The error type that a validator raises, as `PydanticCustomError(NOT_HELD, ...)`, to refuse a
value that its type does not hold. `Open` reads such a value from storage as `Unknown`, as it reads
a value that a `Literal` or an `Enum` does not hold. Any other error still raises."""

_NOT_HELD: Final = frozenset({"literal_error", "enum", NOT_HELD})


@final
@dataclass(frozen=True)
class Unknown:
    """A value of an open enum that this build does not know. A dump writes `value` back
    unchanged."""

    value: str


@final
@dataclass(frozen=True)
class UnknownVariant:
    """A variant of an open union whose tag this build does not know. `stored` is the object as it
    was stored, and a dump writes it back unchanged."""

    stored: dict[str, JsonValue]


class UnopenableType(TypeError):
    """`Open` names no type or more than one, or `OpenUnion` names a union with no
    discriminator."""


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
        if self._unknown is UnknownVariant and not _discriminated(known[0]):
            raise UnopenableType(f"OpenUnion needs a union with a discriminator: {known[0]}")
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
            if self._unknown is Unknown and isinstance(value, str) and _unheld(refused):
                return Unknown(value)
            if self._unknown is UnknownVariant and _untagged(value, refused):
                return UnknownVariant(value)
            raise

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        if self._unknown is Unknown:
            return opened(handler(schema))
        return {**handler(schema), OPEN: True}


def opened(known: JsonSchemaValue) -> JsonSchemaValue:
    """The published schema of an open enum whose known values `known` names: a known value, or
    any other string of at most `UNKNOWN_MAX` characters."""
    unknown = {"type": "string", "maxLength": UNKNOWN_MAX, UNKNOWN: True}
    return {"anyOf": [known, unknown], OPEN: True}


def _discriminated(known: object) -> bool:
    known = getattr(known, "__value__", known)
    return any(
        isinstance(held, Discriminator)
        or (isinstance(held, FieldInfo) and held.discriminator is not None)
        for held in getattr(known, "__metadata__", ())
    )


def _unheld(refused: ValidationError) -> bool:
    return all(error["type"] in _NOT_HELD and error["loc"] == () for error in refused.errors())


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
hold, from storage, as `Unknown`. `E` is a `Literal`, an `Enum`, or a type whose validator refuses
a value it does not hold with `NOT_HELD`. A string that `E` refuses for any other reason still
raises `ValidationError`."""

OpenUnion = Annotated[_U | UnknownVariant, _Opened(UnknownVariant)]
"""A stored union that a later build may add a variant to. `OpenUnion[U]` names a union with a
discriminator, or raises `UnopenableType`. It reads an object whose tag `U` does not name, from
storage, as `UnknownVariant`. An object with no tag, or a known tag and a body that its variant
refuses, still raises `ValidationError`."""
