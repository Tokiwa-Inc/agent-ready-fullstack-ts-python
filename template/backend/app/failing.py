"""How a failure reaches a person: `Failing`, which a declared failure subclasses to carry its own
cause and sentence, and `cause_of`, which names the cause of any error.

The template owns this module and updates it. The project's failures are in `app/failures.py`.
A row stores the cause, and a response carries it as a `Failure` with its sentence. An error's
message goes to the log and never to a row. A failure declared `read_only` is a cause that this
build reads and does not write: a release before the one that raises it declares it.
`docs/adr/template/0031`, `docs/adr/template/0035` and `docs/adr/template/0015`.
"""

import re
from importlib import import_module
from typing import Any, ClassVar, Final, Self, final

DECLARED_IN: Final = ("app.failing", "app.failures")
"""The only modules that may declare a failure."""

CAUSE: Final = re.compile(r"^[a-z][a-z0-9_]*$")
"""How a cause is spelled. An error class is named in CapWords, so a stored class name never reads
as a cause."""

_DECLARED: dict[str, str] = {}
_READ_ONLY: set[str] = set()


class UndeclarableFailure(TypeError):
    """A `Failing` subclass that cannot be a declaration: declared outside `DECLARED_IN`, with a
    cause spelled outside `CAUSE` or already declared, or with no sentence."""


class RaisedReadOnly(TypeError):
    """A `read_only` failure was raised. This build reads its cause and never writes it."""


class Failing(Exception):
    """One cause of a failure that a person reads. Raise a subclass where the work fails.

    `cause` is what a row stores and the contract names. `said` says what happened in plain
    words, and names no part of the system, no count and no instruction. Declaring a subclass
    outside `DECLARED_IN`, or with a cause that another class declares, raises
    `UndeclarableFailure`.

    With `read_only`, this build reads the cause and does not write it, and raising the failure
    raises `RaisedReadOnly` in its place.
    """

    cause: ClassVar[str]
    said: ClassVar[str]
    read_only: ClassVar[bool] = False

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        if cls.cause in _READ_ONLY:
            raise RaisedReadOnly(
                f"{cls.__name__} is read only: this build reads its cause and does not raise it"
            )
        return super().__new__(cls, *args, **kwargs)

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        if cls.__module__ not in DECLARED_IN:
            raise UndeclarableFailure(
                f"{cls.__module__}.{cls.__name__} declares a failure. Declare it in "
                f"app/failures.py, so the contract names its cause."
            )
        cause, said = cls.__dict__.get("cause"), cls.__dict__.get("said")
        if not isinstance(cause, str) or CAUSE.fullmatch(cause) is None:
            raise UndeclarableFailure(f"{cls.__name__}.cause is {cause!r}, not a snake_case name")
        if not isinstance(said, str) or not said:
            raise UndeclarableFailure(f"{cls.__name__}.said is {said!r}, not a sentence")
        if cause in _DECLARED:
            raise UndeclarableFailure(f"{cls.__name__} declares {cause!r}, which is declared")
        _DECLARED[cause] = said
        if cls.__dict__.get("read_only") is True:
            _READ_ONLY.add(cause)


@final
class Internal(Failing):
    """Any error that is not a `Failing`. `cause_of` names it, and nothing raises it."""

    cause = "internal"
    said = "Something went wrong in this service."


@final
class AttemptsSpent(Failing):
    """A job whose last attempt ended with no outcome and no error: its lease ended, or its
    worker stopped."""

    cause = "attempts_spent"
    said = "The work stopped before it could finish."


def cause_of(error: BaseException) -> str:
    """The cause `error` declares, or `Internal`'s for an error that declares none."""
    return error.cause if isinstance(error, Failing) else Internal.cause


def declared() -> dict[str, str]:
    """Each cause declared in `DECLARED_IN`, and its sentence."""
    for module in DECLARED_IN:
        _ = import_module(module)
    return dict(_DECLARED)


def read_only_causes() -> frozenset[str]:
    """Each cause declared in `DECLARED_IN` that this build reads and does not write."""
    _ = declared()
    return frozenset(_READ_ONLY)


def read_only_sentences() -> list[str]:
    """Each sentence that only a `read_only` cause says. A sentence that a written cause says too
    is written."""
    said = declared()
    written = {sentence for cause, sentence in said.items() if cause not in _READ_ONLY}
    return sorted({said[cause] for cause in _READ_ONLY} - written)
