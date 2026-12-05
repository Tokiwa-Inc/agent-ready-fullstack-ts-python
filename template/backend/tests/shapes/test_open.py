"""A read from storage keeps what this build does not know, a dump writes it back unchanged, and
anything but storage still refuses it. `docs/adr/template/0036`."""

import json
import sys
import types
from datetime import date
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal

import pytest
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app import log, shapes
from app.main import create_app
from app.opened import (
    OPEN,
    UNKNOWN,
    UNKNOWN_MAX,
    Open,
    OpenUnion,
    Unknown,
    UnknownVariant,
    UnopenableType,
)
from app.shapes import Location, UndeclaredLocation, UndeclaredReader


def placed(monkeypatch: pytest.MonkeyPatch, *locations: Location[Any]) -> None:
    """Declare `locations`, for this test only, as `app/locations.py` would."""
    monkeypatch.setattr(shapes, "located", lambda: {held.name: held for held in locations})


class Shade(StrEnum):
    LIGHT = "light"
    DARK = "dark"


class Brush(BaseModel):
    kind: Literal["brush"]
    width: int


class Roller(BaseModel):
    kind: Literal["roller"]


Tool = Annotated[Brush | Roller, Field(discriminator="kind")]


class Painted(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="allow")

    state: Open[Literal["open", "closed"]]
    shade: Open[Shade] = Shade.LIGHT
    tool: OpenUnion[Tool] | None = None


LATER: Any = {
    "state": "paused",
    "shade": "matte",
    "tool": {"kind": "sprayer", "nozzle": 2},
    "varnished": True,
}
"""What a later build writes: a new state, shade and tool, and a key that `Painted` does not
name."""


def test_an_older_reader_keeps_each_value_that_a_later_build_wrote_and_writes_it_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    painted = Location("painted.held", Painted)
    placed(monkeypatch, painted)

    read = painted.read(LATER)

    assert (read.state, read.shade) == (Unknown("paused"), Unknown("matte"))
    assert read.tool == UnknownVariant({"kind": "sprayer", "nozzle": 2})
    assert read.model_dump(mode="json") == LATER
    assert painted.read_json(json.dumps(LATER)).model_dump(mode="json") == LATER


def test_each_unknown_read_writes_a_line_without_the_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    painted = Location("painted.held", Painted)
    placed(monkeypatch, painted)
    heard: list[tuple[str, str, str]] = []

    def unknown_read(location: str, kind: str, path: str) -> None:
        heard.append((location, kind, path))

    monkeypatch.setattr(log, "unknown_read", unknown_read)

    _ = painted.read(LATER)

    assert heard == [
        ("painted.held", "value", "state"),
        ("painted.held", "value", "shade"),
        ("painted.held", "variant", "tool"),
    ]


def test_a_known_value_reads_as_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    painted = Location("painted.held", Painted)
    placed(monkeypatch, painted)

    read = painted.read({"state": "open", "shade": "dark", "tool": {"kind": "roller"}})

    assert (read.state, read.shade, read.tool) == ("open", Shade.DARK, Roller(kind="roller"))


@pytest.mark.parametrize(
    "value",
    [{"state": "paused"}, {"state": "open", "tool": {"kind": "sprayer"}}],
    ids=["enum", "union"],
)
def test_a_value_that_this_build_does_not_know_is_refused_outside_storage(
    value: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        _ = Painted.model_validate(value)


def test_code_passes_on_a_value_that_it_read_and_a_dump_writes_it_back() -> None:
    copied = Painted(state=Unknown("paused"), tool=UnknownVariant({"kind": "sprayer"}))

    assert copied.model_dump(mode="json") == {
        "state": "paused",
        "shade": "light",
        "tool": {"kind": "sprayer"},
    }


@pytest.mark.parametrize(
    "tool",
    [{"width": 2}, {"kind": "brush", "width": "wide"}],
    ids=["no tag", "known tag"],
)
def test_storage_refuses_a_variant_that_is_not_an_unknown_tag(
    monkeypatch: pytest.MonkeyPatch, tool: dict[str, Any]
) -> None:
    painted = Location("painted.held", Painted)
    placed(monkeypatch, painted)

    with pytest.raises(ValidationError):
        _ = painted.read({"state": "open", "tool": tool})


def test_storage_refuses_an_unknown_value_that_is_not_a_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    painted = Location("painted.held", Painted)
    placed(monkeypatch, painted)

    with pytest.raises(ValidationError):
        _ = painted.read({"state": 3})


def test_the_published_schema_of_an_open_enum_admits_any_string_in_both_modes() -> None:
    validated = Painted.model_json_schema(mode="validation")["properties"]
    serialized = Painted.model_json_schema(mode="serialization")["properties"]

    assert validated["state"] == {
        "anyOf": [
            {"enum": ["open", "closed"], "type": "string"},
            {"type": "string", "maxLength": UNKNOWN_MAX, UNKNOWN: True},
        ],
        "title": "State",
        OPEN: True,
    }
    assert validated["shade"]["anyOf"][1] == {
        "type": "string",
        "maxLength": UNKNOWN_MAX,
        UNKNOWN: True,
    }
    assert serialized["state"] == validated["state"]


def test_the_published_schema_marks_an_open_union() -> None:
    assert Painted.model_json_schema()["properties"]["tool"]["anyOf"][0][OPEN] is True


def opened_in_requests(spec: dict[str, Any]) -> list[str]:
    """Each schema that a request body or parameter reaches, by name or path, that holds an open
    type."""
    schemas = spec["components"]["schemas"]
    pending: list[tuple[str, Any]] = [
        (f"{method.upper()} {path}", part)
        for path, operations in spec["paths"].items()
        for method, operation in operations.items()
        for part in (operation.get("requestBody", {}), *operation.get("parameters", []))
    ]
    seen: set[str] = set()
    opened: list[str] = []
    while pending:
        where, node = pending.pop()
        if isinstance(node, list):
            pending.extend((where, item) for item in node)
        elif isinstance(node, dict):
            if node.get(OPEN) is True:
                opened.append(where)
            for key, value in node.items():
                if key == "$ref" and isinstance(value, str):
                    name = value.rsplit("/", 1)[1]
                    if name not in seen:
                        seen.add(name)
                        pending.append((name, schemas[name]))
                else:
                    pending.append((where, value))
    return sorted(set(opened))


def test_no_request_holds_an_open_type() -> None:
    opened = opened_in_requests(create_app().openapi())

    assert opened == [], (
        f"{opened} hold an open type, and a request refuses each value that this build does "
        f"not know. Type the request with the known type, not Open or OpenUnion."
    )


class _Asked(BaseModel):
    painted: Painted


def test_the_check_names_each_request_that_holds_an_open_type() -> None:
    app = FastAPI(separate_input_output_schemas=False)

    @app.post("/painted")
    def paint(asked: _Asked) -> None:
        raise NotImplementedError(asked)

    assert opened_in_requests(app.openapi()) == ["Painted"]


def test_open_takes_one_type() -> None:
    with pytest.raises(UnopenableType, match="Unknown opens one type"):
        _ = TypeAdapter(Open[Literal["a"] | int])


def test_open_union_takes_only_a_union_with_a_discriminator() -> None:
    with pytest.raises(UnopenableType, match="discriminator"):
        _ = TypeAdapter(OpenUnion[Annotated[Brush | Roller, Field(title="Tool")]])


class Dated(BaseModel):
    on: Open[date]


def test_storage_refuses_a_string_that_the_type_refuses_for_another_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dated = Location("dated.held", Dated)
    placed(monkeypatch, dated)

    with pytest.raises(ValidationError):
        _ = dated.read({"on": "not a date"})


class Sealed(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    paint: str


def test_a_read_keeps_a_key_that_a_closed_model_does_not_name_and_its_dump_leaves_it_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sealed = Location("sealed.held", Sealed)
    placed(monkeypatch, sealed)
    row = {"paint": "red", "added_later": 1}

    assert sealed.read(row).model_dump() == {"paint": "red"}
    assert sealed.read_json(json.dumps(row)).model_dump() == {"paint": "red"}
    with pytest.raises(ValidationError, match="added_later"):
        _ = Sealed.model_validate(row)


class Swatch(BaseModel):
    paint: str


def test_a_location_reads_as_a_model_it_declares_and_refuses_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sealed = Location("sealed", Sealed, read_as=(Swatch,))
    placed(monkeypatch, sealed)

    assert sealed.read({"paint": "red"}, as_=Swatch) == Swatch(paint="red")
    with pytest.raises(UndeclaredReader, match="Painted"):
        _ = sealed.read({"state": "open"}, as_=Painted)


def test_a_location_that_no_module_declares_reads_nothing() -> None:
    with pytest.raises(UndeclaredLocation, match="app/locations.py"):
        _ = Location("nowhere", Sealed).read({"paint": "red"})


def test_a_location_of_a_module_that_a_located_module_includes_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    walls = Location("walls", Swatch)
    generated = types.ModuleType("generated")
    vars(generated).update(WALLS=walls)
    declaring = types.ModuleType("declaring")
    vars(declaring).update(INCLUDES=(generated,))
    monkeypatch.setattr(shapes, "LOCATED_IN", ("declaring",))
    monkeypatch.setitem(sys.modules, "declaring", declaring)
    shapes.located.cache_clear()
    try:
        assert shapes.located() == {"walls": walls}
    finally:
        shapes.located.cache_clear()
