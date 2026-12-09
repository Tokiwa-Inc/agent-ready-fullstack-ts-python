"""Each query of a block carries its holder and process in a query comment, and no value ends
the comment. `docs/adr/template/0040`."""

import contextlib
from typing import Any

import pytest

from app import units
from app.store.query_comments import Commented, query_comment, with_comment


def test_a_query_comment_sorts_its_keys_and_encodes_every_character_that_could_end_it() -> None:
    comment = query_comment({"route": "GET /runs/{id}", "application": "app web"})

    assert comment == "/*application='app%20web',route='GET%20%2Fruns%2F%7Bid%7D'*/"
    assert query_comment({"route": "*/ DROP TABLE x; '--"}) == (
        "/*route='%2A%2F%20DROP%20TABLE%20x%3B%20%27--'*/"
    )


def test_a_query_that_already_ends_in_a_comment_is_sent_as_it_is() -> None:
    assert with_comment("SELECT 1", "/*route='x'*/") == "SELECT 1 /*route='x'*/"
    assert with_comment("SELECT 1 /*mine*/", "/*route='x'*/") == "SELECT 1 /*mine*/"


class _Sent:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def fetch(self, query: str, *_args: Any) -> list[Any]:
        self.queries.append(query)
        return []

    def is_in_transaction(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("loop", "route"),
    [
        (None, units.UNNAMED),
        ("sweep", "loop%20sweep"),
    ],
)
async def test_each_query_names_the_holder_that_sends_it(loop: str | None, route: str) -> None:
    sent = _Sent()
    conn = Commented(sent, "app worker")

    with units.in_a_loop(loop) if loop is not None else contextlib.nullcontext():
        _ = await conn.fetch("SELECT 1")
    async with units.unit(lambda: "GET /tasks", reads_a_snapshot=False):
        _ = await conn.fetch("SELECT 2")

    assert sent.queries == [
        f"SELECT 1 /*application='app%20worker',route='{route}'*/",
        "SELECT 2 /*application='app%20worker',route='GET%20%2Ftasks'*/",
    ]
    assert conn.is_in_transaction()
