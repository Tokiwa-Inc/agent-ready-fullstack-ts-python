"""`devtools/shapes.py` names each value that a build which serves cannot read, both ways, at each
location, and passes a value or a kind of job that a build reads first.
`docs/adr/template/0035`."""

import json
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, Field, field_serializer

from app.models import JsonObject
from app.shapes import Location
from app.store.jobs import Handler
from app.store.locations import JOB_INPUTS
from devtools.shapes import (
    FORMAT,
    UnjudgedReader,
    UnknownFormat,
    held_shapes,
    jobs_shape,
    location_shape,
    opened,
    shapes,
    unreadable,
)


class Painting(BaseModel):
    paint: str


async def painted(_tenant_id: str, _input: Painting) -> JsonObject:
    return {}


def jobs(**handlers: Handler) -> dict[str, dict[str, Any]]:
    return {JOB_INPUTS: jobs_shape(handlers)}


def test_a_kind_of_job_that_no_build_reads_first_is_unreadable_to_the_serving_build() -> None:
    served = jobs(paint=Handler(Painting, painted))
    candidate = jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted))

    assert unreadable(served, candidate) == [
        "jobs.input: the serving build refuses it as jobs.input: variant-unknown-to-reader "
        "kind='varnish'"
    ]


def test_a_kind_of_job_read_first_and_asked_for_later_is_readable_at_each_step() -> None:
    steps = [
        jobs(paint=Handler(Painting, painted)),
        jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted, read_only=True)),
        jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted)),
    ]

    for older, newer in zip(steps, steps[1:], strict=False):
        assert unreadable(older, newer) == []


def test_a_kind_of_job_removed_while_a_serving_build_asks_for_it_is_unreadable_to_this_tree() -> (
    None
):
    served = jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted))
    candidate = jobs(paint=Handler(Painting, painted))

    assert unreadable(served, candidate) == [
        "jobs.input: this tree refuses it as jobs.input: variant-unknown-to-reader kind='varnish'"
    ]


def test_this_build_reads_every_value_it_writes() -> None:
    built = shapes()

    assert unreadable(built, built) == []
    assert {"tasks", "jobs", "audit_events", JOB_INPUTS} <= set(built)


class Wall(BaseModel):
    id: str
    state: Literal["bare", "painted"]


class WallLater(BaseModel):
    id: str
    state: Literal["bare", "painted", "papered"]
    height: int


class ListedWall(BaseModel):
    state: Literal["bare", "painted"]
    rooms: int


def walls(writer: type[BaseModel]) -> dict[str, dict[str, Any]]:
    return {"walls": location_shape(Location("walls", writer, read_as=(ListedWall,)))}


def test_a_table_refuses_a_new_value_and_a_column_that_an_older_writer_leaves_out() -> None:
    assert unreadable(walls(Wall), walls(WallLater)) == [
        "walls/properties/state: the serving build refuses it as Wall: "
        "enum-value-unknown-to-reader ['papered']",
        "walls/properties/state: the serving build refuses it as ListedWall: "
        "enum-value-unknown-to-reader ['papered']",
        "walls: this tree refuses it as WallLater: required-field-writer-may-omit ['height']",
    ]


def test_a_column_that_a_newer_writer_stops_writing_is_refused() -> None:
    assert unreadable(walls(WallLater), walls(Wall)) == [
        "walls: the serving build refuses it as WallLater: required-field-writer-may-omit "
        "['height']",
        "walls/properties/state: this tree refuses it as Wall: enum-value-unknown-to-reader "
        "['papered']",
        "walls/properties/state: this tree refuses it as ListedWall: "
        "enum-value-unknown-to-reader ['papered']",
    ]


class Unjudged(BaseModel):
    rooms: int


def test_a_reader_that_reads_no_column_the_writer_writes_is_refused() -> None:
    with pytest.raises(UnjudgedReader, match="Unjudged"):
        _ = location_shape(Location("walls", Wall, read_as=(Unjudged,)))


def test_a_model_that_reads_part_of_a_table_is_judged_on_the_columns_the_writer_names() -> None:
    assert unreadable(walls(Wall), walls(Wall)) == []


def test_a_shape_read_with_extra_opens_every_object_of_its_reader() -> None:
    reader = {
        "additionalProperties": False,
        "properties": {"inner": {"$ref": "#/$defs/Inner"}},
        "$defs": {"Inner": {"additionalProperties": False, "type": "object"}},
    }

    assert opened(reader) == {
        "properties": {"inner": {"$ref": "#/$defs/Inner"}},
        "$defs": {"Inner": {"type": "object"}},
    }


class Sorted(BaseModel):
    kinds: Annotated[frozenset[str], Field(min_length=1)]

    @field_serializer("kinds")
    def listed(self, kinds: frozenset[str]) -> list[str]:
        return sorted(kinds)


def test_a_model_with_its_own_serializer_reads_what_it_writes() -> None:
    held = {"sorted": location_shape(Location("sorted.kinds", Sorted))}

    assert unreadable(held, held) == []


def test_the_jobs_shape_does_not_follow_the_order_of_the_kinds() -> None:
    paint, varnish = Handler(Painting, painted), Handler(Painting, painted)

    assert jobs_shape({"paint": paint, "varnish": varnish}) == jobs_shape(
        {"varnish": varnish, "paint": paint}
    )


def test_a_shapes_json_before_locations_is_compared_with_nothing() -> None:
    before = {"jobs": {"reader": {}, "writer": {}}, "Task": {"reader": {}, "writer": {}}}

    assert held_shapes(json.dumps(before), "a commit") is None


def test_a_shapes_json_of_this_format_holds_its_locations() -> None:
    held = {"format": FORMAT, "locations": jobs(paint=Handler(Painting, painted))}

    assert held_shapes(json.dumps(held), "a commit") == held["locations"]


def test_a_shapes_json_of_no_known_format_is_refused() -> None:
    with pytest.raises(UnknownFormat, match="a commit"):
        _ = held_shapes(json.dumps({"format": FORMAT + 1, "locations": {}}), "a commit")


def test_a_shapes_json_of_locations_with_no_format_holds_its_locations() -> None:
    located = jobs(paint=Handler(Painting, painted))

    assert held_shapes(json.dumps(located), "a commit") == located
