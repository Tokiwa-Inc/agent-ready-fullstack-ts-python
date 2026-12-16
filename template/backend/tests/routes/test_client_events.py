"""`POST /client-events`: what the browser may report, and what it may not.

The route is public and its input is untrusted by construction -- anybody can post to it. So
the model is the whole defence: every field is an enum, a bounded identifier or a number, and a
refusal is a `422` rather than a line in the log.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.models.client_events import (
    MAX_CLIENT_EVENTS,
    MAX_DRAW_MILLISECONDS,
    MAX_DRAWN_BYTES,
    MAX_DRAWN_REQUESTS,
)
from app.routes import public
from app.store import Database
from tests.conftest import Logged
from tests.doubles import CANARY
from tests.routed import routed


def an_event(**changed: Any) -> dict[str, Any]:
    return {
        "kind": "query",
        "route": "/widgets/$id",
        "error": "ApiError",
        "status": 500,
        "request_id": "0f8c2c1b9d2e4b6f8a1c3e5d7f9b0a2c",
    } | changed


@pytest.fixture
def client(logged: Logged, database: Database) -> Iterator[TestClient]:
    with TestClient(routed(public.router, database=database)) as fresh:
        logged()
        yield fresh


def a_first_draw(**changed: Any) -> dict[str, Any]:
    return {
        "kind": "first_draw",
        "route": "/widgets/$id",
        "requests": 2,
        "rounds": 1,
        "bytes": 4200,
        "milliseconds": 640,
    } | changed


def reported(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [one for one in lines if one["message"] == "client event"]


def test_an_event_is_accepted_and_logged_as_the_client_sent_it(
    client: TestClient, logged: Logged
) -> None:
    answered = client.post("/client-events", json={"events": [an_event()]})

    assert answered.status_code == 204
    [line] = reported(logged())
    assert line["severity"] == "WARNING"
    assert line["source"] == "client"
    assert line["kind"] == "query"
    assert line["route"] == "/widgets/$id"
    assert line["error"] == "ApiError"
    assert line["status"] == 500
    assert line["failed_request_id"] == "0f8c2c1b9d2e4b6f8a1c3e5d7f9b0a2c"


def test_an_event_with_nothing_to_name_is_accepted(client: TestClient, logged: Logged) -> None:
    """An error thrown before the router matched, with no request behind it."""
    answered = client.post(
        "/client-events",
        json={"events": [an_event(kind="uncaught", route=None, status=None, request_id=None)]},
    )

    assert answered.status_code == 204
    assert len(reported(logged())) == 1


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param(an_event(error=CANARY), id="free text as the error name"),
        pytest.param(an_event(route=f"/widgets/{CANARY}"), id="free text in the route"),
        pytest.param(an_event(request_id=CANARY), id="free text as the request id"),
        pytest.param(an_event(message=CANARY), id="a field nobody declared"),
        pytest.param(an_event(kind="debug"), id="a kind nobody declared"),
        pytest.param(an_event(status=42), id="a status that is not one"),
    ],
)
def test_anything_that_could_carry_free_text_is_refused_and_not_logged(
    client: TestClient, logged: Logged, refused: dict[str, Any]
) -> None:
    answered = client.post("/client-events", json={"events": [refused]})

    assert answered.status_code == 422
    assert reported(logged()) == []


def test_a_batch_is_bounded_both_ways(client: TestClient, logged: Logged) -> None:
    assert client.post("/client-events", json={"events": []}).status_code == 422
    too_many = [an_event()] * (MAX_CLIENT_EVENTS + 1)
    assert client.post("/client-events", json={"events": too_many}).status_code == 422
    assert reported(logged()) == []


def test_a_first_draw_is_accepted_beside_a_failure_and_never_logged(
    client: TestClient, logged: Logged
) -> None:
    answered = client.post("/client-events", json={"events": [a_first_draw(), an_event()]})

    assert answered.status_code == 204
    assert len(reported(logged())) == 1


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param(a_first_draw(route=f"/widgets/{CANARY}"), id="free text in the route"),
        pytest.param(a_first_draw(route=None), id="no route"),
        pytest.param(a_first_draw(requests=-1), id="fewer than no requests"),
        pytest.param(a_first_draw(rounds=MAX_DRAWN_REQUESTS + 1), id="rounds past the bound"),
        pytest.param(a_first_draw(bytes=MAX_DRAWN_BYTES + 1), id="bytes past the bound"),
        pytest.param(
            a_first_draw(milliseconds=MAX_DRAW_MILLISECONDS + 1), id="a draw past the bound"
        ),
        pytest.param(a_first_draw(error="ApiError"), id="a field of a failure"),
    ],
)
def test_a_first_draw_out_of_its_bounds_is_refused(
    client: TestClient, refused: dict[str, Any]
) -> None:
    assert client.post("/client-events", json={"events": [refused]}).status_code == 422
