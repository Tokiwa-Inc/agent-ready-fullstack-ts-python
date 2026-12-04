"""A failure as a person reads it: its declared cause, and the sentence that says what happened.

A field named `error` or `failure`, or ending in `_error` or `_failure`, in a response is a
`Failure`. `tests/failures/test_failure_fields.py` holds every response to that.
A build reads a cause that a later build declares as `Unknown`, and says `Internal`'s sentence
for it. `docs/adr/template/0031` and `docs/adr/template/0036`.
"""

from typing import Annotated, ClassVar

from pydantic import AfterValidator, BaseModel, ConfigDict, WithJsonSchema, computed_field
from pydantic_core import PydanticCustomError

from app.failing import CAUSE, Internal, declared
from app.opened import NOT_HELD, OPEN, Open, Unknown

SAID = declared()
"""Each declared cause, and its sentence."""


def _declared(cause: str) -> str:
    if cause not in SAID:
        raise PydanticCustomError(NOT_HELD, "'{cause}' is not a declared cause", {"cause": cause})
    return cause


Cause = Annotated[
    str,
    AfterValidator(_declared),
    WithJsonSchema({"type": "string", "enum": list(SAID)}),
]
"""A cause that `app/failing.py` or `app/failures.py` declares. Any other name fails validation."""


def _spelled(cause: str | Unknown) -> str | Unknown:
    if isinstance(cause, Unknown) and CAUSE.fullmatch(cause.value) is None:
        raise ValueError(f"{cause.value!r} is not a declared cause")
    return cause


StoredCause = Annotated[Open[Cause], AfterValidator(_spelled)]
"""A cause as storage holds it: a declared cause, or, from storage, a cause that a later build
declares, as `Unknown`. A name that `CAUSE` does not spell fails validation."""


Said = Annotated[
    str,
    WithJsonSchema({"type": "string", "enum": sorted(set(SAID.values())), OPEN: True}),
]
"""A sentence that a declared cause says. It is open: a later build declares more."""


class Failure(BaseModel):
    """Why some work failed. It holds no text but the sentence its cause declares. A cause that
    this build does not know, read from storage, is `Unknown`, and says `Internal`'s sentence."""

    model_config: ClassVar[ConfigDict] = ConfigDict(json_schema_mode_override="serialization")

    cause: StoredCause

    @computed_field
    @property
    def said(self) -> Said:
        match self.cause:
            case Unknown():
                return Internal.said
            case str() as cause:
                return SAID[cause]
