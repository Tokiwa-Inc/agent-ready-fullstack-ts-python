"""A shape is the JSON Schema of a value that one build writes and another build reads.

Data outlives code, so a build reads values that a later build wrote. A read from storage keeps
what it does not know. It keeps a key that its model does not name, and `app/opened.py` keeps a
value of an open enum or union. `from_storage` is the one way to read, and it writes the line
`unknown value read` for each value that it keeps, so a row that is wrong is seen too.
`docs/adr/template/0035` and `docs/adr/template/0036`.
"""

from functools import cache
from importlib import import_module
from typing import Any, Final, final, overload

from pydantic import BaseModel, TypeAdapter

from app import log
from app.opened import StorageRead


def from_storage[T](adapter: TypeAdapter[T], value: object, where: str) -> T:
    """`value`, read from storage at `where` through `adapter`. It keeps a key that a model does not
    name, even a model with `extra="forbid"`, and a value of an open type that it does not know.
    It writes `unknown value read` for each such value. Raises `ValidationError` on a value that
    the type does not read."""
    read = StorageRead()
    held = adapter.validate_python(value, context=read, extra="allow")
    _reported(read, where)
    return held


def _reported(read: StorageRead, where: str) -> None:
    for kept in read.kept:
        log.unknown_read(where, kept.kind, kept.field, kept.known)


LOCATED_IN: Final = ("app.store.locations", "app.locations")
"""The only modules that may declare a `Location`: the template's, and the project's. Each may
name, in `INCLUDES`, modules whose locations count as its own: a module that a generator writes."""

INCLUDES: Final = "INCLUDES"
"""The name of the tuple of modules, in a module of `LOCATED_IN`, whose locations count too."""


class UndeclaredLocation(LookupError):
    """A `Location` read, or was built, outside the modules in `LOCATED_IN`, or shares its name
    with another."""


class UndeclaredReader(LookupError):
    """A read names a model that its `Location` does not declare."""


@final
class Location[T]:
    """A place where one build writes a value and another build reads it.

    `name` is a table, for a row that a model reads column by column; a column, as
    `table.column`, for one JSON value; or a name with a colon, for a value outside the database,
    such as `config:devcontainer`. `writer` is the type that this build writes there. `read_as`
    are other models that read part of it, as a `SELECT` of some columns does.

    `read` and `read_json` read from here as `from_storage` reads. A model with `extra="allow"`
    writes a key that it does not name back in its dump, and any other model leaves it out. A read of a location that `LOCATED_IN` does not declare raises
    `UndeclaredLocation`, and a read as a model it does not declare raises `UndeclaredReader`.
    """

    @overload
    def __init__(
        self,
        name: str,
        writer: type[T],
        *,
        read_as: tuple[type[BaseModel], ...] = (),
    ) -> None: ...

    @overload
    def __init__(
        self: "Location[Any]",
        name: str,
        writer: object,
        *,
        read_as: tuple[type[BaseModel], ...] = (),
    ) -> None: ...

    def __init__(
        self,
        name: str,
        writer: object,
        *,
        read_as: tuple[type[BaseModel], ...] = (),
    ) -> None:
        self.name = name
        self.writer = writer
        self.read_as = read_as

    @property
    def is_a_table(self) -> bool:
        """Whether a row of a table is read here, one column to one field."""
        return "." not in self.name and ":" not in self.name

    @overload
    def read(self, value: object) -> T: ...

    @overload
    def read[P](self, value: object, *, as_: type[P]) -> P: ...

    def read(self, value: object, *, as_: object = None) -> Any:
        """`value`, read from here, as the writer's type or as `as_`. Raises `ValidationError` on a
        value that the type does not read."""
        return from_storage(_adapter(self._reader(as_)), value, self.name)

    @overload
    def read_json(self, text: str | bytes) -> T: ...

    @overload
    def read_json[P](self, text: str | bytes, *, as_: type[P]) -> P: ...

    def read_json(self, text: str | bytes, *, as_: object = None) -> Any:
        """`text`, JSON read from here, as `read` reads a value."""
        read = StorageRead()
        held = _adapter(self._reader(as_)).validate_json(text, context=read, extra="allow")
        _reported(read, self.name)
        return held

    def _reader(self, as_: object) -> object:
        if located().get(self.name) is not self:
            raise UndeclaredLocation(
                f"{self.name!r} is read, and no module in {LOCATED_IN} declares it. Declare it "
                f"in app/locations.py."
            )
        if as_ is None or as_ is self.writer:
            return self.writer
        if not any(as_ is reader for reader in self.read_as):
            raise UndeclaredReader(f"{self.name!r} declares no reader {as_!r}. Name it in read_as.")
        return as_


@cache
def located() -> dict[str, Location[Any]]:
    """Each `Location` that a module in `LOCATED_IN` declares, or a module in its `INCLUDES`, by
    name. Raises `UndeclaredLocation` when two share a name."""
    found: dict[str, Location[Any]] = {}
    for name in LOCATED_IN:
        module = import_module(name)
        for declaring in (module, *vars(module).get(INCLUDES, ())):
            for held in vars(declaring).values():
                if isinstance(held, Location) and found.setdefault(held.name, held) is not held:
                    raise UndeclaredLocation(f"two locations are named {held.name!r}")
    return found


_ADAPTERS: dict[int, tuple[object, TypeAdapter[Any]]] = {}


def _adapter(shape: object) -> TypeAdapter[Any]:
    held = _ADAPTERS.get(id(shape))
    if held is None or held[0] is not shape:
        held = (shape, TypeAdapter(shape))
        _ADAPTERS[id(shape)] = held
    return held[1]
