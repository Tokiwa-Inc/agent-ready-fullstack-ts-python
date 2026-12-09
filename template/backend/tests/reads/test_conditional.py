"""A conditional part answers its version as an `ETag`, and `304` with no body to a caller that
holds it, alone and in a group. `docs/adr/template/0042`."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.conditional import NOT_STORED, etag_of, named_versions, of_tenant
from app.main import ROUTERS
from app.store import Database
from tests.routed import routed


@pytest.fixture
def client(database: Database) -> Iterator[TestClient]:
    with TestClient(routed(*ROUTERS, database=database)) as fresh:
        yield fresh


def test_a_conditional_part_answers_its_version(client: TestClient) -> None:
    answered = client.get("/tasks")

    assert answered.status_code == 200
    assert answered.headers["etag"].startswith('"')
    assert answered.headers["cache-control"] == NOT_STORED["cache-control"]


def test_a_caller_that_holds_the_version_gets_304_and_no_body(client: TestClient) -> None:
    etag = client.get("/tasks").headers["etag"]

    again = client.get("/tasks", headers={"if-none-match": etag})

    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == etag


def test_a_write_changes_the_version_so_the_caller_reads_again(client: TestClient) -> None:
    etag = client.get("/tasks").headers["etag"]

    client.post("/tasks", json={"title": "New"})
    again = client.get("/tasks", headers={"if-none-match": etag})

    assert again.status_code == 200
    assert again.headers["etag"] != etag
    assert again.json()["tasks"][0]["title"] == "New"


def test_a_part_in_a_group_answers_304_to_the_version_named_for_it(client: TestClient) -> None:
    etag = client.get("/tasks").headers["etag"]

    group = client.get(
        "/reads",
        params=[("part", "/tasks"), ("part", "/tasks?after=1"), ("version", etag), ("version", "")],
    )

    first, second = group.json()["parts"]
    assert (first["status"], first["body"], first["headers"]["etag"]) == (304, "", etag)
    assert second["status"] == 200


def test_a_group_that_names_no_version_answers_each_part_whole(client: TestClient) -> None:
    group = client.get("/reads", params=[("part", "/tasks"), ("part", "/tasks?after=1")])

    assert [part["status"] for part in group.json()["parts"]] == [200, 200]


def test_a_group_whose_versions_do_not_match_its_parts_is_refused(
    client: TestClient,
) -> None:
    group = client.get("/reads", params=[("part", "/tasks"), ("part", "/jobs/x"), ("version", "")])

    assert group.status_code == 422


def test_the_group_s_own_if_none_match_never_reaches_a_part(client: TestClient) -> None:
    etag = client.get("/tasks").headers["etag"]

    group = client.get(
        "/reads",
        params=[("part", "/tasks"), ("part", "/tasks?after=1")],
        headers={"if-none-match": etag},
    )

    assert [part["status"] for part in group.json()["parts"]] == [200, 200]


def test_two_tenants_at_one_version_never_share_an_etag() -> None:
    assert of_tenant("one", "3") != of_tenant("two", "3")


def test_two_builds_at_one_version_never_share_an_etag() -> None:
    assert etag_of("build-1", "3") != etag_of("build-2", "3")


def test_a_validator_past_visible_ascii_is_refused(client: TestClient) -> None:
    group = client.get(
        "/reads",
        params=[("part", "/tasks"), ("part", "/jobs/x"), ("version", "€"), ("version", "")],
    )

    assert group.status_code == 422


def test_any_version_names_no_version_so_a_missing_page_still_answers_404(
    client: TestClient,
) -> None:
    assert client.get("/tasks?after=nope", headers={"if-none-match": "*"}).status_code == 404


@pytest.mark.parametrize(
    "header,validators",
    [
        (None, frozenset()),
        ('"a"', frozenset({'"a"'})),
        ('W/"a", "b"', frozenset({'"a"', '"b"'})),
    ],
)
def test_if_none_match_names_each_validator_weak_or_strong(
    header: str | None, validators: frozenset[str]
) -> None:
    assert named_versions(header) == validators
