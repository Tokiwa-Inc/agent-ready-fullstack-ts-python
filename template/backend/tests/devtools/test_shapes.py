"""`devtools/shapes.py` names each value that a build which serves cannot read, both ways, and
passes a value or a kind of job that a build reads first. `docs/adr/template/0035`."""

import ast
from typing import Any

import pytest
from pydantic import BaseModel

from app.models import JsonObject
from app.shapes import stored as app_stored, stored_json as app_stored_json
from app.store.jobs import Handler
from devtools.shapes import JOBS, UnnamedShape, jobs_shape, opened, readings, shapes, unreadable


class Painting(BaseModel):
    paint: str


async def painted(_tenant_id: str, _input: Painting) -> JsonObject:
    return {}


def jobs(**handlers: Handler) -> dict[str, dict[str, Any]]:
    return {JOBS: jobs_shape(handlers)}


def test_a_kind_of_job_that_no_build_reads_first_is_unreadable_to_the_serving_build() -> None:
    served = jobs(paint=Handler(Painting, painted))
    candidate = jobs(paint=Handler(Painting, painted), varnish=Handler(Painting, painted))

    assert unreadable(served, candidate) == [
        "jobs: the serving build refuses it: variant-unknown-to-reader kind='varnish'"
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
        "jobs: this tree refuses it: variant-unknown-to-reader kind='varnish'"
    ]


def test_this_build_reads_every_value_it_writes() -> None:
    built = shapes()

    assert unreadable(built, built) == []
    assert {"Task", "Job", "Failure", "Actor", JOBS} <= set(built)


def test_a_call_counts_as_a_read_only_when_its_name_binds_the_reader() -> None:
    source = "stored(body)\nread_stored(Painting, row, extra='ignore')\nfrom_json(Painting, text)\n"
    namespace: dict[str, object] = {
        "stored": len,
        "read_stored": app_stored,
        "from_json": app_stored_json,
    }

    assert readings(ast.parse(source), namespace) == [
        ("Painting", 2, "ignore"),
        ("Painting", 3, None),
    ]


def test_an_extra_that_is_not_a_literal_is_refused() -> None:
    with pytest.raises(UnnamedShape, match="extra"):
        _ = readings(ast.parse("stored(Painting, row, extra=how)"), {"stored": app_stored})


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
