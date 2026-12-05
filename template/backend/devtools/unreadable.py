"""The unreadable values between two JSON Schemas: each value that a writer's schema allows and a
reader's schema refuses.

`unreadable_values(reader, writer)` answers with each unreadable value, and with an empty list when
the reader reads every value the writer allows. It judges the part of JSON Schema that pydantic
emits. It raises `UnjudgedKeyword` on a reader keyword it cannot judge, so a narrowing it cannot
see never passes as readable.

An open object accepts a property the writer adds. A closed object refuses it. An enum or a union
that `x-open` marks accepts a value or a variant that the writer adds, as `app.opened.Open` and
`OpenUnion` read it. Neither side holds a branch that `x-unknown` marks: a reader judges an
added value by `x-open`, and a build writes back only the unknown values that it read. A union
branch is matched by its discriminator, or by a property that has one value in every branch. A
writer schema `{"not": {}}` writes no value, and so does an object that requires a property
written so. A writer of only `null` and `boolean` writes each value of those types.
`docs/adr/template/0036`.
"""

import json
from dataclasses import dataclass, field, replace
from typing import Any, Final

from app.opened import OPEN, UNKNOWN

Schema = dict[str, Any] | bool

ANNOTATIONS: Final = frozenset(
    {
        "title",
        "description",
        "default",
        "examples",
        "deprecated",
        "readOnly",
        "writeOnly",
        "$schema",
        "$comment",
        "discriminator",
        "$defs",
    }
)
LOWER: Final = ("minLength", "minItems", "minProperties", "minimum", "exclusiveMinimum")
UPPER: Final = ("maxLength", "maxItems", "maxProperties", "maximum", "exclusiveMaximum")
EXACT: Final = ("pattern", "format", "multipleOf", "uniqueItems")
UNIONS: Final = ("anyOf", "oneOf")
JUDGED: Final = frozenset(
    {
        "type",
        OPEN,
        "enum",
        "const",
        "$ref",
        "properties",
        "required",
        "additionalProperties",
        "propertyNames",
        "items",
        "prefixItems",
        *LOWER,
        *UPPER,
        *EXACT,
        *UNIONS,
    }
)
HERE: Final = "@"


class UnjudgedKeyword(ValueError):
    """A reader schema holds a keyword that `unreadable_values` cannot judge."""


@dataclass(frozen=True)
class UnreadableValue:
    """A place where a value the writer allows fails the reader, and the rule it breaks."""

    path: str
    rule: str
    detail: str


@dataclass
class _Sides:
    reader_root: dict[str, Any]
    writer_root: dict[str, Any]
    judging: set[tuple[str, str]] = field(default_factory=set)
    judged: dict[tuple[str, str], list[UnreadableValue]] = field(default_factory=dict)


def unreadable_values(reader: dict[str, Any], writer: dict[str, Any]) -> list[UnreadableValue]:
    """Each value that `writer` allows and `reader` refuses. Raises `UnjudgedKeyword`."""
    return _unreadable(_Sides(reader, writer), reader, writer, "#")


def _resolved(root: dict[str, Any], node: Schema) -> tuple[Schema, str | None]:
    if isinstance(node, bool) or "$ref" not in node:
        return node, None
    ref = node["$ref"]
    prefix = "#/$defs/"
    if not ref.startswith(prefix):
        raise UnjudgedKeyword(f"a $ref outside $defs: {ref}")
    target, _ = _resolved(root, root["$defs"][ref.removeprefix(prefix)])
    if isinstance(target, bool):
        return target, ref
    siblings = {key: value for key, value in node.items() if key != "$ref"}
    return {**target, **siblings}, ref


def _bare(node: Schema) -> Schema:
    if isinstance(node, bool):
        return node
    return {key: value for key, value in node.items() if key not in ANNOTATIONS}


def _named(node: Schema) -> str:
    return json.dumps(node, sort_keys=True)


def _at(found: list[UnreadableValue], path: str) -> list[UnreadableValue]:
    return [replace(value, path=path + value.path.removeprefix(HERE)) for value in found]


def _unreadable(sides: _Sides, reader: Schema, writer: Schema, path: str) -> list[UnreadableValue]:
    reader, reader_ref = _resolved(sides.reader_root, reader)
    writer, writer_ref = _resolved(sides.writer_root, writer)
    if reader_ref is None and writer_ref is None:
        return _judge(sides, reader, writer, path)
    opened = isinstance(reader, dict) and reader.get(OPEN) is True
    reader_key = f"{reader_ref} {OPEN}" if reader_ref and opened else reader_ref or _named(reader)
    pair = (reader_key, writer_ref or _named(writer))
    if pair in sides.judged:
        return _at(sides.judged[pair], path)
    if pair in sides.judging:
        return []
    sides.judging.add(pair)
    sides.judged[pair] = _judge(sides, reader, writer, HERE)
    sides.judging.discard(pair)
    return _at(sides.judged[pair], path)


def _judge(sides: _Sides, reader: Schema, writer: Schema, path: str) -> list[UnreadableValue]:
    tag = reader.get("discriminator", {}).get("propertyName") if isinstance(reader, dict) else None
    reader, writer = _bare(reader), _bare(writer)
    if (
        reader is True
        or reader == {}
        or writer is False
        or _writes_nothing(sides.writer_root, writer)
    ):
        return []
    if reader is False:
        return [UnreadableValue(path, "reader-refuses-all", "the reader accepts no value here")]
    if writer is True or writer == {}:
        return [UnreadableValue(path, "writer-unconstrained", "the writer allows any value here")]
    unjudged = set(reader) - JUDGED
    if unjudged:
        raise UnjudgedKeyword(f"{path}: the reader uses {sorted(unjudged)}")
    if any(key in writer for key in UNIONS):
        return _writer_union(sides, reader, writer, path)
    if any(key in reader for key in UNIONS):
        return _reader_union(sides, reader, writer, path, tag)
    return _single(sides, reader, writer, path)


def _writes_nothing(root: dict[str, Any], node: Schema) -> bool:
    if isinstance(node, bool):
        return not node
    if node.get("not") == {}:
        return True
    properties = node.get("properties", {})
    required = [
        _resolved(root, properties[name])[0]
        for name in node.get("required", [])
        if name in properties
    ]
    return any(
        shape is False or (isinstance(shape, dict) and shape.get("not") == {}) for shape in required
    )


def _branches(root: dict[str, Any], node: dict[str, Any]) -> list[Schema]:
    shared = {key: value for key, value in node.items() if key not in UNIONS}
    found: list[Schema] = []
    for branch in (branch for key in UNIONS for branch in node.get(key, [])):
        resolved, _ = _resolved(root, branch)
        if isinstance(resolved, dict) and resolved.get(UNKNOWN) is True:
            continue
        if not shared or isinstance(resolved, bool):
            found.append(branch if not shared else resolved)
        else:
            found.append({**shared, **resolved})
    return found


def _writer_union(
    sides: _Sides, reader: dict[str, Any], writer: dict[str, Any], path: str
) -> list[UnreadableValue]:
    return [
        value
        for branch in _branches(sides.writer_root, writer)
        for value in _unreadable(sides, reader, branch, path)
    ]


def _tag_of(root: dict[str, Any], node: Schema, tag: str) -> Any:
    resolved, _ = _resolved(root, node)
    if isinstance(resolved, bool):
        return None
    shape, _ = _resolved(root, resolved.get("properties", {}).get(tag, {}))
    values = _values(shape) if isinstance(shape, dict) else None
    return values[0] if values is not None and len(values) == 1 else None


def _implicit_tag(sides: _Sides, branches: list[Schema], writer: dict[str, Any]) -> str | None:
    for name in writer.get("properties", {}):
        if _tag_of(sides.writer_root, writer, name) is None:
            continue
        if all(_tag_of(sides.reader_root, branch, name) is not None for branch in branches):
            return name
    return None


def _tagged(
    sides: _Sides, branches: list[Schema], writer: dict[str, Any], tag: str | None, *, open_: bool
) -> tuple[list[Schema], UnreadableValue | None]:
    tag = tag or _implicit_tag(sides, branches, writer)
    written = _tag_of(sides.writer_root, writer, tag) if tag else None
    if tag is None or written is None:
        return branches, None
    matching = [branch for branch in branches if _tag_of(sides.reader_root, branch, tag) == written]
    if matching or open_:
        return matching, None
    return [], UnreadableValue(HERE, "variant-unknown-to-reader", f"{tag}={written!r}")


def _reader_union(
    sides: _Sides, reader: dict[str, Any], writer: dict[str, Any], path: str, tag: str | None
) -> list[UnreadableValue]:
    branches, unknown = _tagged(
        sides, _branches(sides.reader_root, reader), writer, tag, open_=reader.get(OPEN) is True
    )
    if unknown is not None:
        return _at([unknown], path)
    if not branches:
        return []
    attempts: list[list[UnreadableValue]] = []
    for branch in branches:
        trial = _Sides(sides.reader_root, sides.writer_root, set(sides.judging), dict(sides.judged))
        found = _unreadable(trial, branch, writer, path)
        if not found:
            sides.judged.update(trial.judged)
            return []
        attempts.append(found)
    return min(attempts, key=lambda found: (_wrong_type(found, path), len(found)))


def _wrong_type(found: list[UnreadableValue], path: str) -> bool:
    return any(value.path == path and value.rule == "type-unknown-to-reader" for value in found)


def _values(node: dict[str, Any]) -> list[Any] | None:
    if "const" in node:
        return [node["const"]]
    return node.get("enum")


def _types(node: dict[str, Any]) -> set[str] | None:
    declared = node.get("type")
    if declared is None:
        values = _values(node)
        return None if values is None else {_type_of(value) for value in values}
    return {declared} if isinstance(declared, str) else set(declared)


def _type_of(value: Any) -> str:
    match value:
        case None:
            return "null"
        case bool():
            return "boolean"
        case int():
            return "integer"
        case float():
            return "number"
        case str():
            return "string"
        case list():
            return "array"
        case _:
            return "object"


FINITE: Final = {"null": [None], "boolean": [True, False]}
"""Each JSON type that has a short list of values, and that list. A writer schema with only these
types writes only these values."""


def _finite(writer: dict[str, Any]) -> list[Any] | None:
    types = _types(writer)
    if not types or not types <= FINITE.keys():
        return None
    return [value for kind in sorted(types) for value in FINITE[kind]]


def _enumerated(reader: dict[str, Any], writer: dict[str, Any], path: str) -> list[UnreadableValue]:
    allowed, written = _values(reader), _values(writer)
    if written is None:
        written = _finite(writer)
    if written is None:
        return [UnreadableValue(path, "writer-not-enumerated", f"the reader allows only {allowed}")]
    unknown = [value for value in written if value not in (allowed or [])]
    return [UnreadableValue(path, "enum-value-unknown-to-reader", f"{unknown}")] if unknown else []


def _widened(reader: dict[str, Any], writer: dict[str, Any], path: str) -> list[UnreadableValue]:
    allowed, written = _types(reader), _types(writer)
    if allowed is None:
        return []
    if written is None:
        return [
            UnreadableValue(path, "writer-untyped", f"the reader allows only {sorted(allowed)}")
        ]
    integer_as_number = {"integer"} if "number" in allowed else set()
    widened = written - allowed - integer_as_number
    return (
        [UnreadableValue(path, "type-unknown-to-reader", f"{sorted(widened)}")] if widened else []
    )


def _single(
    sides: _Sides, reader: dict[str, Any], writer: dict[str, Any], path: str
) -> list[UnreadableValue]:
    if _values(reader) is not None and reader.get(OPEN) is not True:
        return _enumerated(reader, writer, path)
    found = _widened(reader, writer, path)
    if found:
        return found
    found = _bounds(reader, writer, path)
    kinds = _types(writer) or _types(reader) or set()
    if "object" in kinds:
        found.extend(_object(sides, reader, writer, path))
    if "array" in kinds:
        found.extend(_array(sides, reader, writer, path))
    return found


def _bounds(reader: dict[str, Any], writer: dict[str, Any], path: str) -> list[UnreadableValue]:
    raised = [
        UnreadableValue(path, "lower-bound-raised", f"{key} {writer.get(key)} < {reader[key]}")
        for key in LOWER
        if key in reader and (key not in writer or writer[key] < reader[key])
    ]
    lowered = [
        UnreadableValue(path, "upper-bound-lowered", f"{key} {writer.get(key)} > {reader[key]}")
        for key in UPPER
        if key in reader and (key not in writer or writer[key] > reader[key])
    ]
    changed = [
        UnreadableValue(path, "constraint-changed", f"{key} {writer.get(key)!r} != {reader[key]!r}")
        for key in EXACT
        if key in reader and writer.get(key) != reader[key]
    ]
    return [*raised, *lowered, *changed]


def _object(
    sides: _Sides, reader: dict[str, Any], writer: dict[str, Any], path: str
) -> list[UnreadableValue]:
    found = _properties(sides, reader, writer, path)
    found.extend(_map(sides, reader, writer, path))
    if "propertyNames" in reader:
        names = writer.get("propertyNames", True)
        found.extend(_unreadable(sides, reader["propertyNames"], names, f"{path}/propertyNames"))
    omitted = sorted(set(reader.get("required", [])) - set(writer.get("required", [])))
    if omitted:
        found.append(UnreadableValue(path, "required-field-writer-may-omit", f"{omitted}"))
    return found


def _properties(
    sides: _Sides, reader: dict[str, Any], writer: dict[str, Any], path: str
) -> list[UnreadableValue]:
    known = reader.get("properties", {})
    extra = reader.get("additionalProperties", True)
    found: list[UnreadableValue] = []
    for name, shape in writer.get("properties", {}).items():
        where = f"{path}/properties/{name}"
        if name in known:
            found.extend(_unreadable(sides, known[name], shape, where))
        elif extra is False:
            found.append(UnreadableValue(where, "property-unknown-to-closed-reader", name))
        elif isinstance(extra, dict):
            found.extend(_unreadable(sides, extra, shape, where))
    return found


def _map(
    sides: _Sides, reader: dict[str, Any], writer: dict[str, Any], path: str
) -> list[UnreadableValue]:
    written = writer.get("additionalProperties", True)
    if not isinstance(written, dict):
        return []
    extra = reader.get("additionalProperties", True)
    where = f"{path}/additionalProperties"
    if extra is False:
        return [UnreadableValue(where, "map-into-closed-reader", "the writer is a map")]
    found = _unreadable(sides, extra, written, where) if isinstance(extra, dict) else []
    named = writer.get("properties", {})
    for name, shape in reader.get("properties", {}).items():
        if name not in named:
            found.extend(_unreadable(sides, shape, written, f"{path}/properties/{name}"))
    return found


def _array(
    sides: _Sides, reader: dict[str, Any], writer: dict[str, Any], path: str
) -> list[UnreadableValue]:
    found: list[UnreadableValue] = []
    reader_prefix = reader.get("prefixItems", [])
    for index, shape in enumerate(writer.get("prefixItems", [])):
        allowed = reader_prefix[index] if index < len(reader_prefix) else reader.get("items", True)
        found.extend(_unreadable(sides, allowed, shape, f"{path}/prefixItems/{index}"))
    if "items" in reader and writer.get("items", True) is not False:
        found.extend(
            _unreadable(sides, reader["items"], writer.get("items", True), f"{path}/items")
        )
    return found
