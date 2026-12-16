"""A job's input is validated twice: outside storage when it is asked for, and from storage when
a worker runs it. `docs/adr/template/0036`."""

from typing import Literal

import pytest
from pydantic import BaseModel, ValidationError, model_serializer

from app.failing import Internal
from app.models.failures import Failure
from app.models.jobs import JsonObject
from app.opened import Open, Unknown
from app.store.jobs import DeathRolledBack, Handler


class Mixing(BaseModel):
    paint: Open[Literal["red", "blue"]]


async def mixed(_tenant_id: str, input: Mixing) -> JsonObject:
    match input.paint:
        case Unknown(value):
            return {"left": value}
        case paint:
            return {"mixed": paint}


MIXES = Handler(Mixing, mixed)


def test_an_ask_writes_the_input_as_its_type_dumps_it() -> None:
    assert MIXES.written({"paint": "red"}) == {"paint": "red"}


def test_an_ask_refuses_a_value_that_its_type_does_not_hold() -> None:
    with pytest.raises(ValidationError, match="Input should be"):
        _ = MIXES.written({"paint": "violet"})


async def test_a_worker_keeps_a_value_and_a_key_that_a_later_build_wrote() -> None:
    assert await MIXES("a-tenant", {"paint": "violet", "thinned": True}) == {"left": "violet"}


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


async def test_a_dead_job_reaches_the_work_with_its_stored_input_and_failure() -> None:
    heard: list[tuple[str, Mixing, Failure]] = []

    async def failed(tenant_id: str, input: Mixing, failure: Failure) -> None:
        heard.append((tenant_id, input, failure))

    internal = Failure(cause=Internal.cause)
    await Handler(Mixing, mixed, failed=failed).dead("a-tenant", {"paint": "violet"}, internal)

    assert heard == [("a-tenant", Mixing(paint=Unknown("violet")), internal)]


async def test_work_that_raises_on_a_dead_job_rolls_the_death_back() -> None:
    async def failed(_tenant_id: str, _input: Mixing, _failure: Failure) -> None:
        raise ConnectionError("the record could not be written")

    handler = Handler(Mixing, mixed, failed=failed)

    with pytest.raises(DeathRolledBack) as raised:
        await handler.dead("a-tenant", {"paint": "red"}, Failure(cause=Internal.cause))
    assert isinstance(raised.value.__cause__, ConnectionError)


def test_a_handler_names_the_work_it_was_given() -> None:
    assert (MIXES.input, MIXES.run) == (Mixing, mixed)
