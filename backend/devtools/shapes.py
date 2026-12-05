"""Writes `shapes.json`, and compares it with the `shapes.json` of the merge base on main.

`export <path>` writes one shape for each `Location` that `app.shapes.located` finds, and one
for the inputs of the jobs that `app/jobs.py` runs: the schema that this build writes there, and
the schema that each model that reads it reads.

`check [<commit> ...]` compares `shapes.json` in the working tree with the copy at each commit,
both ways: the build of the commit reads what this tree writes, and this tree reads what the
build of the commit wrote. With no commit named, it compares with the merge base of HEAD and the
main branch of `origin`: the branch that `origin/HEAD` names, or else `origin/main` or
`origin/master`. While `origin` has no branch, or there is no `origin`, the merge base is HEAD. A
commit with no `shapes.json` predates the shapes, and is compared with nothing. It exits 1 and
names each unreadable value. Each reader keeps a key that it does not name, as `Location.read`
does, and the reader of the jobs keeps a kind that it does not run, as the claim does. A tree that
does not retire each kind that the commit's build retires fails too.
`docs/adr/template/0036`.
"""

import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from importlib import import_module
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import TypeAdapter

from app.identity.shared import SENTINEL_TENANT
from app.opened import OPEN
from app.shapes import Location, located
from app.store.jobs import JOB_INPUTS, Handler, Kinds, Retired
from app.store.memory import MemoryDatabase
from devtools.unreadable import UnreadableValue, unreadable_values

BACKEND: Final = Path(__file__).resolve().parents[1]
APP: Final = BACKEND / "app"
SHAPES: Final = "shapes.json"
MAINS: Final = ("origin/main", "origin/master")
FORMAT: Final = 2
"""The format of `shapes.json` that this build writes: the shapes by location."""


class NoMainBranch(RuntimeError):
    """`origin` has branches, and none of them is its main branch by any name this knows."""


class NoMergeBase(RuntimeError):
    """The `origin` remote exists and HEAD shares no commit with its main branch here."""


def keeping_keys(schema: Any) -> Any:
    """`schema` with no object that refuses a property it does not name, as a read from storage
    reads it."""
    if isinstance(schema, list):
        return [keeping_keys(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: keeping_keys(value)
        for key, value in schema.items()
        if not (key == "additionalProperties" and value is False)
    }


class UnjudgedReader(TypeError):
    """A model that reads a location shares its name with another reader of it, or reads no
    property that the writer names, so nothing would judge it."""


def _label(location: Location[Any], model: object) -> str:
    return model.__name__ if isinstance(model, type) else location.name


def location_shape(location: Location[Any]) -> dict[str, Any]:
    """The shape of `location`: whether it is a table, what this build writes there, and what each
    model that reads it reads. What it writes is what the writer's type validates: a stored value
    reads back through the same type, and a custom serializer can hide that type's schema. Raises
    `UnjudgedReader` on a reader that nothing would judge."""
    writer = TypeAdapter(location.writer).json_schema(mode="validation")
    readers: dict[str, dict[str, Any]] = {}
    for model in (location.writer, *location.read_as):
        label = _label(location, model)
        reader = keeping_keys(TypeAdapter(model).json_schema(mode="validation"))
        if readers.setdefault(label, reader) is not reader:
            raise UnjudgedReader(f"{location.name!r} has two readers named {label}")
        if location.is_a_table and not set(reader.get("properties", {})) & set(
            writer.get("properties", {})
        ):
            raise UnjudgedReader(f"{label} reads no column of {location.name!r} that it writes")
    return {"table": location.is_a_table, "writer": writer, "readers": readers}


def _variant(kind: str, input: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"kind": {"const": kind}, "input": input},
        "required": ["kind", "input"],
    }


def jobs_shape(kinds: Mapping[str, Handler | Retired]) -> dict[str, Any]:
    """The shape of the jobs of `kinds`: a kind and its input. The writer holds each kind that a
    handler runs. The reader holds each kind, retired ones too, with any input of a retired kind,
    and is open at the kind. The kinds are in order of name, whatever the order of `kinds`."""
    handlers = {kind: run for kind, run in sorted(kinds.items()) if isinstance(run, Handler)}
    retired = sorted(kind for kind, run in kinds.items() if isinstance(run, Retired))
    keyed, definitions = TypeAdapter.json_schemas(
        [(kind, "validation", TypeAdapter(handler.input)) for kind, handler in handlers.items()]
    )
    variants = [_variant(kind, keyed[kind, "validation"]) for kind in handlers]
    read = sorted(
        [*variants, *(_variant(kind, {"type": "object"}) for kind in retired)],
        key=lambda variant: variant["properties"]["kind"]["const"],
    )
    return {
        "table": False,
        "writer": {"anyOf": variants, **definitions},
        "readers": {JOB_INPUTS: keeping_keys({"anyOf": read, OPEN: True, **definitions})},
        "retired": retired,
    }


def retired_kinds(shape: dict[str, Any]) -> set[str]:
    """The kinds that the jobs shape `shape` retires. A shape that a release before 0.121.0 wrote
    has no `retired`, and retires no kind."""
    return set(shape["retired"]) if "retired" in shape else set()


def _retired_kinds_kept(committed: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    return [
        f"{JOB_INPUTS}: this tree drops the retired kind {kind!r}, or runs it again: keep "
        f"Retired() for it, and give new work a new kind"
        for kind in sorted(retired_kinds(committed) - retired_kinds(candidate))
    ]


def shapes() -> dict[str, dict[str, Any]]:
    """Each shape of this build, by name: the schema it reads and the schema it writes. It loads
    `app.main` first, so the project's modules load in the order that the app loads them."""
    _ = import_module("app.main")
    kinds: Callable[[MemoryDatabase], Kinds] = import_module("app.jobs").kinds
    found = {name: location_shape(location) for name, location in sorted(located().items())}
    return {
        **found,
        JOB_INPUTS: jobs_shape(kinds(MemoryDatabase(SENTINEL_TENANT, kinds=lambda _: {}))),
    }


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, check=False, cwd=BACKEND.parent
    )


def _base() -> list[str]:
    if _git("rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
        return []
    main = _main()
    if main is None:
        return ["HEAD"]
    base = _git("merge-base", "HEAD", main)
    if base.returncode != 0:
        raise NoMergeBase(
            f"HEAD shares no commit with {main} here, so nothing says what main wrote. Fetch "
            f"it from origin, with the history down to the merge base."
        )
    return [base.stdout.strip()]


def _main() -> str | None:
    named = _git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD").stdout.split()
    for main in [*named, *MAINS]:
        if _git("rev-parse", "--verify", "--quiet", main).returncode == 0:
            return main
    if _git("for-each-ref", "--format=%(refname)", "refs/remotes/origin/").stdout.split():
        raise NoMainBranch(
            f"origin has branches, and none is {' or '.join(MAINS)}. Run "
            f"`git remote set-head origin --auto`, so origin/HEAD names its main branch."
        )
    return None


class UnknownFormat(ValueError):
    """A `shapes.json` holds neither this format nor the one before it."""


def held_shapes(text: str, where: str) -> dict[str, dict[str, Any]] | None:
    """The shapes that `text`, a `shapes.json`, holds, by location: this format, or the same
    locations without it, as 0.114.0 to 0.115.1 wrote them. `None` for the format of 0.110.0 to
    0.113.x, which keyed a shape by a call to `stored` and held one reader. Raises
    `UnknownFormat`, naming `where`, on any other."""
    held = json.loads(text)
    if held.get("format") == FORMAT:
        return held["locations"]
    if "format" not in held and all(
        isinstance(shape, dict) and set(shape) == {"table", "readers", "writer"}
        for shape in held.values()
    ):
        return held
    if "format" not in held and all(
        isinstance(shape, dict) and set(shape) == {"reader", "writer"} for shape in held.values()
    ):
        return None
    raise UnknownFormat(f"{where} holds a {SHAPES} of no format that this build reads")


def _at(commit: str) -> tuple[dict[str, dict[str, Any]] | None, str]:
    shown = _git("show", f"{commit}:./{SHAPES}")
    if shown.returncode != 0:
        _git("rev-parse", "--verify", "--quiet", f"{commit}^0").check_returncode()
        return None, f"{commit} has no {SHAPES}"
    held = held_shapes(shown.stdout, commit)
    return held, f"{commit} holds the {SHAPES} of a release before 0.114.0"


def _within(reader: dict[str, Any], *writers: dict[str, Any]) -> dict[str, Any]:
    named = {key for writer in writers for key in writer.get("properties", {})}
    return {
        **reader,
        "properties": {
            key: value for key, value in reader.get("properties", {}).items() if key in named
        },
        "required": [key for key in reader.get("required", []) if key in named],
    }


def knowing_each_value(schema: Any) -> Any:
    """`schema` with no `x-open`: a reader that knows each value of each enum and union."""
    if isinstance(schema, list):
        return [knowing_each_value(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {key: knowing_each_value(value) for key, value in schema.items() if key != OPEN}


def unreadable(
    committed: dict[str, dict[str, Any]], candidate: dict[str, dict[str, Any]]
) -> list[str]:
    """Each value that one of the two builds writes and the other refuses, as a line that names
    the location, the build and the model that refuses it, and where. The commit's build reads
    with its open types open. This tree reads knowing each value. A line for a value or a variant
    that the commit's build does not know names the field to open. A model
    that reads part of a table is judged on each column that the writer of either build names, so
    a column that one build stops writing is judged, and a column of a joined table is not."""
    found: list[str] = []
    for name in sorted(set(committed) & set(candidate)):
        ways = {
            "the commit's build": (committed[name], candidate[name], False),
            "this tree": (candidate[name], committed[name], True),
        }
        for refuses, (reading, writing, knows_all) in ways.items():
            writer = writing["writer"]
            for model, read in reading["readers"].items():
                reader = knowing_each_value(read) if knows_all else read
                judged = _within(reader, writer, reading["writer"]) if reading["table"] else reader
                found.extend(
                    f"{name}{value.path.removeprefix('#')}: {refuses} refuses it as {model}: "
                    f"{value.rule} {value.detail}{'' if knows_all else _to_open(value)}"
                    for value in unreadable_values(judged, writer)
                )
    if JOB_INPUTS in committed and JOB_INPUTS in candidate:
        found.extend(_retired_kinds_kept(committed[JOB_INPUTS], candidate[JOB_INPUTS]))
    return found


def _to_open(value: UnreadableValue) -> str:
    if value.rule not in ("enum-value-unknown-to-reader", "variant-unknown-to-reader"):
        return ""
    field = (
        value.path.rpartition("/properties/")[2].split("/")[0]
        if "/properties/" in value.path
        else None
    )
    return f": open the field {field!r}" if field else ": open the type at this path"


def check(commits: list[str], tree: Path) -> int:
    candidate = held_shapes(tree.read_text(encoding="utf-8"), "this tree")
    if candidate is None:
        raise UnknownFormat(
            f"this tree holds the {SHAPES} of a release before 0.114.0. Run make openapi."
        )
    found: list[str] = []
    for commit in commits or _base():
        committed, why = _at(commit)
        if committed is None:
            print(f"shapes: {why}, so it is compared with nothing")
            continue
        for name in sorted(set(committed) ^ set(candidate)):
            held = "only this tree" if name in candidate else f"only {commit[:12]}"
            print(f"shapes: {name} is a location of {held}, so it is compared with nothing")
        found.extend(f"shapes: {commit[:12]}: {line}" for line in unreadable(committed, candidate))
    for line in found:
        print(line, file=sys.stderr)
    if found:
        print(
            "\nOne build writes a value that the other build refuses. For a new value or "
            "variant that the commit's build refuses, open the field that the line names, with "
            "Open or OpenUnion from app.opened, and release that before the value. Any other "
            "line is a change that breaks a reader: keep the old value readable. If main "
            "already reads it, your copy of origin is old: fetch origin, and check again. "
            "docs/adr/template/0036.",
            file=sys.stderr,
        )
    return 1 if found else 0


def main() -> None:
    match sys.argv[1:]:
        case ["export", destination]:
            held = {"format": FORMAT, "locations": shapes()}
            Path(destination).write_text(json.dumps(held, indent=2, sort_keys=True) + "\n")
        case ["check", *commits]:
            raise SystemExit(check(commits, BACKEND.parent / SHAPES))
        case _:
            print(
                "usage: shapes.py export <path> | shapes.py check [<commit> ...]", file=sys.stderr
            )
            raise SystemExit(2)


if __name__ == "__main__":
    main()
