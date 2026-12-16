"""`devtools/shapes.py` names each value that one build writes and the other cannot read, both
ways, at each location. The commit's build keeps a value or a kind of job that this tree adds,
and this tree must know each one that the commit's build writes. `docs/adr/template/0036`."""

import json
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, Field, field_serializer

from app.models.jobs import JsonObject
from app.opened import Open
from app.shapes import Location
from app.store.jobs import JOB_INPUTS, Handler, Retired
from devtools.shapes import (
    FORMAT,
    UnjudgedReader,
    UnknownFormat,
    held_shapes,
    jobs_shape,
    keeping_keys,
    location_shape,
    shapes,
    unreadable,
)


class Painting(BaseModel):
    paint: str


async def painted(_tenant_id: str, _input: Painting) -> JsonObject:
    return {}


def jobs(**kinds: Handler | Retired) -> dict[str, dict[str, Any]]:
    return {JOB_INPUTS: jobs_shape(kinds)}


def test_a_kind_of_job_that_this_tree_adds_waits_for_it_and_is_readable() -> None:
    committed = jobs(paint=Handler(Painting, painted))
    candidate = jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted))

    assert unreadable(committed, candidate) == []


def test_a_kind_of_job_that_this_tree_removes_is_unreadable_to_this_tree() -> None:
    committed = jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted))
    candidate = jobs(paint=Handler(Painting, painted))

    assert unreadable(committed, candidate) == [
        "jobs.input: this tree refuses it as jobs.input: variant-unknown-to-reader kind='varnish'"
    ]


def test_a_kind_of_job_that_this_tree_retires_is_readable_to_this_tree() -> None:
    committed = jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted))
    candidate = jobs(paint=Handler(Painting, painted), varnish=Retired())

    assert unreadable(committed, candidate) == []


def test_a_retired_kind_of_job_that_this_tree_drops_is_refused() -> None:
    committed = jobs(paint=Handler(Painting, painted), varnish=Retired())

    assert unreadable(committed, jobs(paint=Handler(Painting, painted))) == [
        "jobs.input: this tree drops the retired kind 'varnish', or runs it again: keep "
        "Retired() for it, and give new work a new kind"
    ]


def test_a_retired_kind_of_job_that_this_tree_runs_again_is_refused() -> None:
    committed = jobs(paint=Handler(Painting, painted), varnish=Retired())
    candidate = jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted))

    assert unreadable(committed, candidate) == [
        "jobs.input: this tree drops the retired kind 'varnish', or runs it again: keep "
        "Retired() for it, and give new work a new kind"
    ]


def test_a_jobs_shape_before_retired_kinds_retires_none() -> None:
    committed = jobs(paint=Handler(Painting, painted))
    del committed[JOB_INPUTS]["retired"]

    assert unreadable(committed, jobs(paint=Handler(Painting, painted))) == []


def test_a_first_kind_of_job_is_readable_to_a_build_that_runs_none() -> None:
    assert unreadable(jobs(), jobs(paint=Handler(Painting, painted))) == []


def test_the_last_kind_of_job_that_this_tree_removes_is_unreadable_to_this_tree() -> None:
    assert unreadable(jobs(paint=Handler(Painting, painted)), jobs()) == [
        "jobs.input: this tree refuses it as jobs.input: variant-unknown-to-reader kind='paint'"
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


def walls(
    writer: type[BaseModel], *, read_as: tuple[type[BaseModel], ...] = (ListedWall,)
) -> dict[str, dict[str, Any]]:
    return {"walls": location_shape(Location("walls", writer, read_as=read_as))}


def test_a_table_refuses_a_new_value_and_a_column_that_an_older_writer_leaves_out() -> None:
    assert unreadable(walls(Wall), walls(WallLater)) == [
        "walls/properties/state: the commit's build refuses it as Wall: "
        "enum-value-unknown-to-reader ['papered']: open the field 'state'",
        "walls/properties/state: the commit's build refuses it as ListedWall: "
        "enum-value-unknown-to-reader ['papered']: open the field 'state'",
        "walls: this tree refuses it as WallLater: required-field-writer-may-omit ['height']",
    ]


def test_a_column_that_a_newer_writer_stops_writing_is_refused() -> None:
    assert unreadable(walls(WallLater), walls(Wall)) == [
        "walls: the commit's build refuses it as WallLater: required-field-writer-may-omit "
        "['height']",
        "walls/properties/state: this tree refuses it as Wall: enum-value-unknown-to-reader "
        "['papered']",
        "walls/properties/state: this tree refuses it as ListedWall: "
        "enum-value-unknown-to-reader ['papered']",
    ]


class OpenWall(BaseModel):
    id: str
    state: Open[Literal["bare", "painted"]]


class OpenWallLater(BaseModel):
    id: str
    state: Open[Literal["bare", "painted", "papered"]]


def test_an_open_value_that_this_tree_adds_is_readable_and_one_it_removes_is_not() -> None:
    older, newer = walls(OpenWall, read_as=()), walls(OpenWallLater, read_as=())

    assert unreadable(older, newer) == []
    assert unreadable(newer, older) == [
        "walls/properties/state: this tree refuses it as OpenWall: enum-value-unknown-to-reader "
        "['papered']"
    ]


class Unjudged(BaseModel):
    rooms: int


def test_a_reader_that_reads_no_column_the_writer_writes_is_refused() -> None:
    with pytest.raises(UnjudgedReader, match="Unjudged"):
        _ = location_shape(Location("walls", Wall, read_as=(Unjudged,)))


def test_a_model_that_reads_part_of_a_table_is_judged_on_the_columns_the_writer_names() -> None:
    assert unreadable(walls(Wall), walls(Wall)) == []


def test_a_reader_keeps_a_key_at_every_object() -> None:
    reader = {
        "additionalProperties": False,
        "properties": {"inner": {"$ref": "#/$defs/Inner"}},
        "$defs": {"Inner": {"additionalProperties": False, "type": "object"}},
    }

    assert keeping_keys(reader) == {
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
    del located[JOB_INPUTS]["retired"]

    assert held_shapes(json.dumps(located), "a commit") == located
