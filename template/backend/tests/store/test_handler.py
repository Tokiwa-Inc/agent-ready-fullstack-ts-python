"""A job's input is validated twice: outside storage when it is asked for, and from storage when
a worker runs it. `docs/adr/template/0035`."""

from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, ValidationError, model_serializer

from app.failing import Internal
from app.models import Failure, JsonObject
from app.shapes import FROM_STORAGE, ReadOnly
from app.store.jobs import AskedReadOnly, DeathRolledBack, Handler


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


async def test_a_dead_job_reaches_the_work_with_its_stored_input_and_failure() -> None:
    heard: list[tuple[str, Mixing, Failure]] = []

    async def failed(tenant_id: str, input: Mixing, failure: Failure) -> None:
        heard.append((tenant_id, input, failure))

    internal = Failure(cause=Internal.cause)
    await Handler(Mixing, mixed, failed=failed).dead("a-tenant", {"paint": "violet"}, internal)

    assert heard == [
        ("a-tenant", Mixing.model_validate({"paint": "violet"}, context=FROM_STORAGE), internal)
    ]


async def test_work_that_raises_on_a_dead_job_rolls_the_death_back() -> None:
    async def failed(_tenant_id: str, _input: Mixing, _failure: Failure) -> None:
        raise ConnectionError("the record could not be written")

    handler = Handler(Mixing, mixed, failed=failed)

    with pytest.raises(DeathRolledBack) as raised:
        await handler.dead("a-tenant", {"paint": "red"}, Failure(cause=Internal.cause))
    assert isinstance(raised.value.__cause__, ConnectionError)


def test_a_handler_names_the_work_it_was_given() -> None:
    assert (MIXES.input, MIXES.run) == (Mixing, mixed)
