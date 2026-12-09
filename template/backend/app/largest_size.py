"""The largest size of an answer: the most bytes it can take, worked out from its schema before the
app runs. `openapi.json` names it on each operation whose answers fit the default limit, as
`x-largest-size`. `docs/adr/template/0028`.
"""

import json
from collections.abc import Iterator
from typing import Any, Final

from app.response_limits import DEFAULT_BYTES

LARGEST_SIZE: Final = "x-largest-size"
"""The extension on an operation that names the largest size of its successful answers. An
operation with an answer that has no largest size, or one over `DEFAULT_BYTES`, does not carry
it."""

NUMBER_BYTES: Final = 24
"""The most bytes a JSON number takes: a 64-bit integer, or a float as Python writes one."""

CHARACTER_BYTES: Final = 6
"""The most bytes one character of a JSON string takes: `\\u001f`."""

FIXED_FORMATS: Final = {"uuid": 38, "date-time": 40, "date": 12}
"""The most bytes a string of each format takes, quotes included."""

_SCALARS: Final = {"null": 4, "boolean": 5, "integer": NUMBER_BYTES, "number": NUMBER_BYTES}
"""The most bytes a JSON value of each type that holds nothing else takes."""

Schemas = dict[str, Any]


class Unbounded(Exception):
    """A part of a schema has no largest size. The message names its path in the answer."""

    def __init__(self, where: str, why: str) -> None:
        super().__init__(f"{where} {why}")


def largest(schema: Schemas, schemas: Schemas, where: str, seen: frozenset[str]) -> int:
    """The most bytes a JSON value that `schema` describes takes. `schemas` holds each schema it
    may refer to, and `seen` each one it is already inside. Raises `Unbounded`."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        if name in seen:
            raise Unbounded(where, f"refers to {name} inside itself")
        return largest(schemas[name], schemas, where, seen | {name})
    branches = schema.get("anyOf", schema.get("oneOf"))
    if branches is not None:
        return max(largest(branch, schemas, where, seen) for branch in branches)
    listed = [schema["const"]] if "const" in schema else schema.get("enum")
    if listed is not None:
        return max(len(json.dumps(value).encode()) for value in listed)
    kind = schema.get("type")
    if isinstance(kind, list):
        return max(largest({**schema, "type": one}, schemas, where, seen) for one in kind)
    if kind in _SCALARS:
        return _SCALARS[kind]
    if kind not in _HOLDERS:
        raise Unbounded(where, "may hold any JSON value")
    return _HOLDERS[kind](schema, schemas, where, seen)


def _string(schema: Schemas, _schemas: Schemas, where: str, _seen: frozenset[str]) -> int:
    if "maxLength" in schema:
        return 2 + CHARACTER_BYTES * int(schema["maxLength"])
    if schema.get("format") in FIXED_FORMATS:
        return FIXED_FORMATS[schema["format"]]
    raise Unbounded(where, "is a string with no maxLength")


def _array(schema: Schemas, schemas: Schemas, where: str, seen: frozenset[str]) -> int:
    if "maxItems" not in schema:
        raise Unbounded(where, "is an array with no maxItems")
    item = largest(schema.get("items", {}), schemas, f"{where}[]", seen)
    return 2 + int(schema["maxItems"]) * (item + 1)


def _object(schema: Schemas, schemas: Schemas, where: str, seen: frozenset[str]) -> int:
    size = 2 + sum(
        len(json.dumps(name).encode()) + 2 + largest(value, schemas, f"{where}.{name}", seen)
        for name, value in schema.get("properties", {}).items()
    )
    more = schema.get("additionalProperties", False)
    if more is False:
        return size
    if "maxProperties" not in schema:
        raise Unbounded(where, "holds any number of keys, with no maxProperties")
    names = schema.get("propertyNames", {"type": "string"})
    key = _string(names, schemas, f"{where} key", seen)
    value = largest(more if isinstance(more, dict) else {}, schemas, f"{where}.*", seen)
    return size + int(schema["maxProperties"]) * (key + 2 + value)


_HOLDERS: Final = {"string": _string, "array": _array, "object": _object}
"""How to work out the most bytes a value of each type that holds other values takes."""


def answered(operation: Schemas) -> Iterator[Schemas]:
    """The schema of each successful answer of `operation`, of each media type."""
    for status, answer in operation.get("responses", {}).items():
        if status.startswith("2"):
            for content in answer.get("content", {}).values():
                yield content.get("schema", {})


def named(spec: Schemas) -> Schemas:
    """`spec`, with `x-largest-size` on each operation whose successful answers each have a
    largest size: the largest of them, when it fits `DEFAULT_BYTES`. Changes `spec` in place, and
    answers it."""
    schemas = spec.get("components", {}).get("schemas", {})
    for operations in spec["paths"].values():
        for operation in operations.values():
            try:
                sizes = [
                    largest(schema, schemas, "$", frozenset()) for schema in answered(operation)
                ]
            except Unbounded:
                continue
            if sizes and max(sizes) <= DEFAULT_BYTES:
                operation[LARGEST_SIZE] = max(sizes)
    return spec
