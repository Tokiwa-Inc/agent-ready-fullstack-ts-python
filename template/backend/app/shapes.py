"""A shape is the JSON Schema of a value that one build writes and another build reads.

A release that adds a value to a shape reads it first and writes it later. `ReadOnly` names the
values that this build reads and does not write. A model refuses each of them, unless `stored`
reads it from storage. The schema a model publishes for validation leaves them out, because a
request must not send one. The schema it publishes for serialization keeps them, because a
response can carry one that the build read. Both name them under `x-read-only`. `read_first` and
`written` turn either into the schema that this build reads, and the one that it writes.
`docs/adr/template/0035`.
"""

from enum import Enum
from typing import Any, Final, Literal, final, overload

from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler, TypeAdapter, ValidationInfo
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

    Validation outside `stored` raises `ValidationError` on each of them. The validation schema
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


@overload
def stored[T](shape: type[T], value: object, *, extra: Extra | None = None) -> T: ...


@overload
def stored(shape: object, value: object, *, extra: Extra | None = None) -> Any: ...


def stored(shape: object, value: object, *, extra: Extra | None = None) -> Any:
    """`value`, which this build read from its own storage, as `shape`: a model, or any type that
    a `TypeAdapter` takes, such as `list[Model]` or an annotated union. It accepts the values that
    `ReadOnly` names. Raises `ValidationError` on a value that `shape` does not read.

    With `extra`, each model in `shape` reads a field that it does not name, as `extra` says:
    a field that a newer build added. A closed model then leaves that field out of its dump, so
    a write of the value back loses it."""
    return _adapter(shape).validate_python(value, context=FROM_STORAGE, extra=extra)


@overload
def stored_json[T](shape: type[T], text: str | bytes, *, extra: Extra | None = None) -> T: ...


@overload
def stored_json(shape: object, text: str | bytes, *, extra: Extra | None = None) -> Any: ...


def stored_json(shape: object, text: str | bytes, *, extra: Extra | None = None) -> Any:
    """`text`, JSON that this build read from its own storage, as `shape`, as `stored` reads a
    value."""
    return _adapter(shape).validate_json(text, context=FROM_STORAGE, extra=extra)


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
