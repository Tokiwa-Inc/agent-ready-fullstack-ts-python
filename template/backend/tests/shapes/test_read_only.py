"""A value that `ReadOnly` names is read from storage and refused anywhere else, and the schema
that a model publishes leaves it out. `docs/adr/template/0035`."""

import json
import sys
import types
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from pydantic.json_schema import JsonSchemaMode

from app import shapes
from app.shapes import (
    READ_ONLY,
    Location,
    ReadOnly,
    UndeclaredLocation,
    UndeclaredReader,
    UnheldValue,
    read_first,
    written,
)


def placed(monkeypatch: pytest.MonkeyPatch, *locations: Location[Any]) -> None:
    """Declare `locations`, for this test only, as `app/locations.py` would."""
    monkeypatch.setattr(shapes, "located", lambda: {held.name: held for held in locations})


class Shade(Enum):
    LIGHT = "light"
    DARK = "dark"


class Painted(BaseModel):
    state: Annotated[Literal["open", "closed", "paused"], ReadOnly("paused")]
    shade: Annotated[Shade, ReadOnly(Shade.DARK)] = Shade.LIGHT


class Framed(BaseModel):
    painted: Painted


class Tagged(BaseModel):
    kind: Annotated[Literal["later"], ReadOnly("later")]


@pytest.mark.parametrize(
    "value", [{"state": "paused"}, {"state": "open", "shade": "dark"}], ids=["literal", "enum"]
)
def test_a_value_that_read_only_names_is_refused_outside_storage(value: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="is read only"):
        _ = Painted.model_validate(value)


def test_storage_reads_each_value_that_read_only_names(monkeypatch: pytest.MonkeyPatch) -> None:
    framed = Location("framed", Framed)
    placed(monkeypatch, framed)

    read = framed.read({"painted": {"state": "paused", "shade": "dark"}})

    assert (read.painted.state, read.painted.shade) == ("paused", Shade.DARK)


def test_a_value_that_read_only_does_not_name_is_written() -> None:
    assert Painted(state="open").model_dump(mode="json") == {"state": "open", "shade": "light"}


def test_the_validation_schema_leaves_each_read_only_value_out_and_names_it() -> None:
    properties = Painted.model_json_schema(mode="validation")["properties"]

    assert properties["state"]["enum"] == ["open", "closed"]
    assert properties["state"][READ_ONLY] == ["paused"]
    assert properties["shade"]["enum"] == ["light"]


def test_the_serialization_schema_keeps_each_read_only_value_and_names_it() -> None:
    properties = Painted.model_json_schema(mode="serialization")["properties"]

    assert properties["state"]["enum"] == ["open", "closed", "paused"]
    assert properties["state"][READ_ONLY] == ["paused"]
    assert properties["shade"]["enum"] == ["light", "dark"]


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_either_published_schema_gives_what_this_build_reads_and_writes(
    mode: JsonSchemaMode,
) -> None:
    published = Painted.model_json_schema(mode=mode)

    assert read_first(published)["properties"]["state"]["enum"] == ["open", "closed", "paused"]
    assert written(published)["properties"]["state"]["enum"] == ["open", "closed"]


def test_a_variant_whose_tag_is_read_only_is_never_written() -> None:
    tag = written(Tagged.model_json_schema(mode="serialization"))["properties"]["kind"]

    assert tag["not"] == {}
    assert "enum" not in tag


def test_the_schema_this_build_reads_holds_each_read_only_value() -> None:
    read = read_first(Painted.model_json_schema())["properties"]
    tag = read_first(Tagged.model_json_schema())["properties"]["kind"]

    assert read["state"]["enum"] == ["open", "closed", "paused"]
    assert READ_ONLY not in read["state"]
    assert (tag["enum"], "not" in tag) == (["later"], False)


def test_a_read_only_value_that_the_type_does_not_hold_is_refused() -> None:
    class Misspelt(BaseModel):
        state: Annotated[Literal["open", "closed"], ReadOnly("pasued")]

    with pytest.raises(UnheldValue, match="pasued"):
        _ = Misspelt.model_json_schema()


Paints = list[Annotated[Literal["red", "violet"], ReadOnly("violet")]]


class Brush(BaseModel):
    kind: Literal["brush"]
    paint: Annotated[Literal["red", "violet"], ReadOnly("violet")]


class Roller(BaseModel):
    kind: Literal["roller"]


Tool = Annotated[Brush | Roller, Field(discriminator="kind")]


def test_storage_reads_a_shape_that_is_not_a_model(monkeypatch: pytest.MonkeyPatch) -> None:
    paints, tools = Location("paints.held", Paints), Location("tools.held", Tool)
    placed(monkeypatch, paints, tools)

    assert paints.read(["red", "violet"]) == ["red", "violet"]
    tool = tools.read({"kind": "brush", "paint": "violet"})

    assert isinstance(tool, Brush)
    assert tool.paint == "violet"


def test_a_shape_that_is_not_a_model_refuses_a_read_only_value_outside_storage() -> None:
    with pytest.raises(ValidationError, match="is read only"):
        _ = TypeAdapter(Paints).validate_python(["violet"])


class Sealed(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    paint: str


def test_a_location_read_with_extra_reads_a_field_that_a_closed_model_does_not_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened, closed = (
        Location("sealed.opened", Sealed, extra="ignore"),
        Location("sealed.closed", Sealed),
    )
    placed(monkeypatch, opened, closed)
    row = {"paint": "red", "added_later": 1}

    assert opened.read(row) == Sealed(paint="red")
    assert opened.read_json(json.dumps(row)) == Sealed(paint="red")
    with pytest.raises(ValidationError, match="added_later"):
        _ = closed.read(row)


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
