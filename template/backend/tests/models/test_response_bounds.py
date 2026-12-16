"""Every successful answer of every route has a largest size, worked out from its schema before the
app runs, and that size fits the default limit of a response. `UNBOUNDED_ANSWERS` in
`tests/integration/filled.py` names each route that does not fit yet. `docs/adr/template/0028`."""

import re
from collections.abc import Iterator
from typing import Final

import pytest

from app.largest_size import LARGEST_SIZE, Schemas, Unbounded, answered, largest, named
from app.main import create_app
from app.models.failures import Failure
from app.response_limits import DEFAULT_BYTES
from tests.integration.filled import UNBOUNDED_ANSWERS


def over(schema: Schemas, schemas: Schemas) -> str | None:
    """Why an answer of `schema` does not fit the default limit, or `None` when it fits."""
    try:
        size = largest(schema, schemas, "$", frozenset())
    except Unbounded as unbounded:
        return str(unbounded)
    return None if size <= DEFAULT_BYTES else f"answers up to {size} bytes, over {DEFAULT_BYTES}"


def answers() -> Iterator[tuple[str, str | None]]:
    """Each route, as `METHOD /path`, with why one of its successful answers does not fit, or
    `None` when each fits. An answer of each media type counts, so a text or a file answer is
    walked as a JSON one is."""
    spec = create_app().openapi()
    schemas = spec.get("components", {}).get("schemas", {})
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            whys = [
                why for schema in answered(operation) if (why := over(schema, schemas)) is not None
            ]
            yield f"{method.upper()} {path}", next(iter(whys), None)


def test_every_answer_has_a_largest_size_that_fits_the_default_limit() -> None:
    found = [
        f"{route}: {why}"
        for route, why in answers()
        if route not in UNBOUNDED_ANSWERS and why is not None
    ]

    assert found == [], (
        "Bound each part of these answers in its model: at_most on a str, max_length on a "
        "list. Or name the route in UNBOUNDED_ANSWERS with a reason.\n" + "\n".join(found)
    )


def test_every_route_that_unbounded_answers_names_is_still_unbounded() -> None:
    routes = dict(answers())

    assert [route for route in UNBOUNDED_ANSWERS if route not in routes] == []
    assert [route for route in UNBOUNDED_ANSWERS if routes[route] is None] == []
    assert [route for route, reason in UNBOUNDED_ANSWERS.items() if not reason.strip()] == []


def test_the_contract_names_the_largest_size_of_each_answer_that_has_one() -> None:
    paths = create_app().openapi()["paths"]

    assert paths["/tasks"]["get"][LARGEST_SIZE] > 0
    assert LARGEST_SIZE not in paths["/jobs/{id}"]["get"]


def test_the_contract_names_no_largest_size_over_the_default_limit() -> None:
    wide = {"type": "array", "maxItems": DEFAULT_BYTES, "items": SMALL}
    answer = {"responses": {"200": {"content": {"application/json": {"schema": wide}}}}}
    fits = {"responses": {"200": {"content": {"application/json": {"schema": SMALL}}}}}

    spec = named({"paths": {"/wide": {"get": answer}, "/fits": {"get": fits}}})

    assert LARGEST_SIZE not in spec["paths"]["/wide"]["get"]
    assert spec["paths"]["/fits"]["get"][LARGEST_SIZE] == 8


def test_an_answer_that_holds_a_failure_has_a_largest_size() -> None:
    schema = Failure.model_json_schema(mode="serialization")

    assert over(schema, schema.get("$defs", {})) is None


SMALL: Final = {"type": "string", "maxLength": 1}


@pytest.mark.parametrize(
    "schema,where",
    [
        ({"type": "array", "items": SMALL}, "$ is an array with no maxItems"),
        ({"type": "string"}, "$ is a string with no maxLength"),
        ({}, "$ may hold any JSON value"),
        ({"$ref": "#/components/schemas/Node"}, "$.child refers to Node inside itself"),
        (
            {"type": "object", "additionalProperties": SMALL},
            "$ holds any number of keys, with no maxProperties",
        ),
        (
            {"type": "object", "properties": {"rows": {"type": "array", "items": {}}}},
            "$.rows is an array with no maxItems",
        ),
    ],
)
def test_an_unbounded_part_is_named_by_its_path(schema: Schemas, where: str) -> None:
    schemas = {
        "Node": {"type": "object", "properties": {"child": {"$ref": "#/components/schemas/Node"}}}
    }

    with pytest.raises(Unbounded, match=f"^{re.escape(where)}$"):
        largest(schema, schemas, "$", frozenset())


def test_a_bounded_answer_is_its_parts_added_up() -> None:
    page = {
        "type": "object",
        "properties": {"rows": {"type": "array", "maxItems": 2, "items": SMALL}, "next": SMALL},
    }

    assert largest(page, {}, "$", frozenset()) == 2 + (6 + 2 + (2 + 2 * (8 + 1))) + (6 + 2 + 8)


@pytest.mark.parametrize(
    "schema,size",
    [
        ({"enum": ["a", "bcd"]}, 5),
        ({"const": "ab"}, 4),
        ({"type": "string", "format": "uuid"}, 38),
        ({"anyOf": [SMALL, {"type": "null"}]}, 8),
        ({"type": ["string", "null"], "maxLength": 1}, 8),
        ({"type": "boolean"}, 5),
    ],
)
def test_a_bounded_part_takes_its_largest_size(schema: Schemas, size: int) -> None:
    assert largest(schema, {}, "$", frozenset()) == size


def test_an_answer_over_the_default_limit_is_reported_with_its_size() -> None:
    wide = {"type": "array", "maxItems": DEFAULT_BYTES, "items": SMALL}

    assert over(wide, {}) == f"answers up to {2 + DEFAULT_BYTES * 9} bytes, over {DEFAULT_BYTES}"
