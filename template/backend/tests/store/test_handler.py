"""A job's input is validated twice: outside storage when it is asked for, and from storage when
a worker runs it. `docs/adr/template/0035`."""

from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, ValidationError, model_serializer

from app.models import JsonObject
from app.shapes import ReadOnly
from app.store.jobs import AskedReadOnly, Handler


class Mixing(BaseModel):
    paint: Annotated[Literal["red", "blue", "violet"], ReadOnly("violet")]


async def mixed(_tenant_id: str, input: Mixing) -> JsonObject:
    return {"mixed": input.paint}


MIXES = Handler(Mixing, mixed)


def test_an_ask_writes_the_input_as_its_type_dumps_it() -> None:
    assert MIXES.written({"paint": "red"}) == {"paint": "red"}


@pytest.mark.parametrize(
    ("input", "refused"),
    [({"paint": "violet"}, "is read only"), ({"paint": "green"}, "Input should be")],
    ids=["read only", "not held"],
)
def test_an_ask_refuses_an_input_that_its_type_does_not_write(
    input: JsonObject, refused: str
) -> None:
    with pytest.raises(ValidationError, match=refused):
        _ = MIXES.written(input)


async def test_a_worker_runs_a_stored_input_that_holds_a_read_only_value() -> None:
    assert await MIXES("a-tenant", {"paint": "violet"}) == {"mixed": "violet"}


class Spoken(BaseModel):
    word: str

    @model_serializer
    def said(self) -> str:
        return self.word


async def spoken(_tenant_id: str, input: Spoken) -> JsonObject:
    return {"said": input.word}


def test_an_input_that_is_not_stored_as_a_json_object_is_refused_at_the_ask() -> None:
    with pytest.raises(ValidationError, match="valid dictionary"):
        _ = Handler(Spoken, spoken).written({"word": "hello"})


async def test_a_read_only_kind_runs_and_is_not_asked_for() -> None:
    read_only = Handler(Mixing, mixed, read_only=True)

    with pytest.raises(AskedReadOnly):
        _ = read_only.written({"paint": "red"})
    assert await read_only("a-tenant", {"paint": "red"}) == {"mixed": "red"}
