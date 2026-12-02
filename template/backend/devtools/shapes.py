"""Writes `shapes.json`, and compares it with the `shapes.json` of each commit that a build serves.

`export <path>` writes one shape for each name that `app.shapes.stored` reads in `app/`, and one
for the jobs that `app/jobs.py` runs: the schema that this build reads, and the schema that it
writes.

`check [<commit> ...]` compares `shapes.json` in the working tree with the copy at each commit,
both ways: the build of the commit reads what this tree writes, and this tree reads what the
build of the commit wrote. With no commit named, it compares with each ref under `refs/serving/`
and with the merge base of HEAD and the main branch of `origin`: the branch that
`origin/HEAD` names, or else `origin/main` or `origin/master`. While `origin` has no branch, or
there is no `origin`, the merge base is HEAD. A commit with no `shapes.json` predates the shapes, and is compared with
nothing. It exits 1 and names each unreadable value. `docs/adr/template/0035`.
"""

import ast
import json
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import TypeAdapter
from pydantic.json_schema import JsonSchemaMode

from app.identity.shared import SENTINEL_TENANT
from app.jobs import kinds
from app.shapes import read_first, stored, stored_json, written
from app.store.jobs import Handler
from app.store.memory import MemoryDatabase
from devtools.unreadable import unreadable_values

BACKEND: Final = Path(__file__).resolve().parents[1]
APP: Final = BACKEND / "app"
SHAPES: Final = "shapes.json"
SERVING: Final = "refs/serving/"
MAINS: Final = ("origin/main", "origin/master")
JOBS: Final = "jobs"
READERS: Final = (stored, stored_json)


class UnnamedShape(TypeError):
    """A call to `stored` or `stored_json` names its shape, or gives its `extra`, by something other
    than a plain name or a literal."""


class TwoShapesOneName(TypeError):
    """Two modules name two different shapes by one name, so one shape would hide the other."""


class NoMainBranch(RuntimeError):
    """`origin` has branches, and none of them is its main branch by any name this knows."""


class NoMergeBase(RuntimeError):
    """The `origin` remote exists and HEAD shares no commit with its main branch here."""


def _dotted(path: Path) -> str:
    return path.relative_to(BACKEND).with_suffix("").as_posix().replace("/", ".")


def readings(tree: ast.AST, namespace: dict[str, object]) -> list[tuple[str, int, str | None]]:
    """Each call in `tree` to `stored` or `stored_json`, by whatever name `namespace` binds them:
    the name of the shape it reads, its line, and its `extra`."""
    found: list[tuple[str, int, str | None]] = []
    for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
        if not isinstance(call.func, ast.Name) or namespace.get(call.func.id) not in READERS:
            continue
        named = call.args[0]
        if not isinstance(named, ast.Name):
            raise UnnamedShape(f"line {call.lineno} names its shape by an expression")
        extra = next((given.value for given in call.keywords if given.arg == "extra"), None)
        if extra is not None and not (
            isinstance(extra, ast.Constant) and extra.value in ("ignore", "allow")
        ):
            raise UnnamedShape(f"line {call.lineno} gives extra by an expression")
        found.append((named.id, call.lineno, None if extra is None else str(extra.value)))
    return found


def _imports_the_readers(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.ImportFrom) and node.module == "app.shapes" for node in ast.walk(tree)
    )


def _read_shapes() -> dict[str, tuple[object, str | None]]:
    found: dict[str, tuple[object, str | None]] = {}
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if not _imports_the_readers(tree):
            continue
        namespace = vars(import_module(_dotted(path)))
        for name, line, extra in readings(tree, namespace):
            reading = (namespace[name], extra)
            if found.setdefault(name, reading) != reading:
                raise TwoShapesOneName(
                    f"{path}:{line} reads {name}, which names another shape, or is read with "
                    f"another extra, elsewhere"
                )
    return found


def opened(schema: Any) -> Any:
    """`schema` with no object that refuses a property it does not name."""
    if isinstance(schema, list):
        return [opened(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: opened(value)
        for key, value in schema.items()
        if not (key == "additionalProperties" and value is False)
    }


def _shape(shape: object, extra: str | None) -> dict[str, Any]:
    adapter = TypeAdapter(shape)
    reader = read_first(adapter.json_schema(mode="validation"))
    return {
        "reader": reader if extra is None else opened(reader),
        "writer": written(adapter.json_schema(mode="serialization")),
    }


def _variant(kind: str, input: dict[str, Any], *, written: bool) -> dict[str, Any]:
    tag = {"const": kind} if written else {"not": {}}
    return {
        "type": "object",
        "properties": {"kind": tag, "input": input},
        "required": ["kind", "input"],
    }


def jobs_shape(handlers: dict[str, Handler]) -> dict[str, Any]:
    """The shape of the jobs that `handlers` run: a kind and its input. A kind that is read only
    is read, and not written."""
    if not handlers:
        return {"reader": {"enum": []}, "writer": {"not": {}}}
    modes: tuple[JsonSchemaMode, ...] = ("validation", "serialization")
    keyed, definitions = TypeAdapter.json_schemas(
        [
            (kind, mode, TypeAdapter(handler.input))
            for kind, handler in handlers.items()
            for mode in modes
        ]
    )
    reader = [_variant(kind, keyed[kind, "validation"], written=True) for kind in handlers]
    writer = [
        _variant(kind, keyed[kind, "serialization"], written=not handler.read_only)
        for kind, handler in handlers.items()
    ]
    return {
        "reader": read_first({"anyOf": reader, **definitions}),
        "writer": written({"anyOf": writer, **definitions}),
    }


def shapes() -> dict[str, dict[str, Any]]:
    """Each shape of this build, by name: the schema it reads and the schema it writes."""
    handlers = dict(kinds(MemoryDatabase(SENTINEL_TENANT, kinds=lambda _: {})))
    found = {name: _shape(*reading) for name, reading in sorted(_read_shapes().items())}
    return {**found, JOBS: jobs_shape(handlers)}


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, check=False, cwd=BACKEND.parent
    )


def _served() -> list[str]:
    serving = _git("for-each-ref", "--format=%(objectname)", SERVING)
    serving.check_returncode()
    commits = serving.stdout.split()
    if _git("rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
        return commits
    main = _main()
    if main is None:
        return [*commits, "HEAD"]
    base = _git("merge-base", "HEAD", main)
    if base.returncode != 0:
        raise NoMergeBase(
            f"HEAD shares no commit with {main} here, so nothing says what main serves. Fetch "
            f"it from origin, with the history down to the merge base."
        )
    return [*commits, base.stdout.strip()]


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


def _at(commit: str) -> dict[str, dict[str, Any]] | None:
    shown = _git("show", f"{commit}:./{SHAPES}")
    if shown.returncode != 0:
        _git("rev-parse", "--verify", "--quiet", f"{commit}^0").check_returncode()
        return None
    return json.loads(shown.stdout)


def unreadable(
    served: dict[str, dict[str, Any]], candidate: dict[str, dict[str, Any]]
) -> list[str]:
    """Each value that one of the two builds writes and the other refuses, as a line that names
    the shape, the build that refuses it, and where."""
    found: list[str] = []
    for name in sorted(set(served) & set(candidate)):
        ways = {
            "the serving build": (served[name]["reader"], candidate[name]["writer"]),
            "this tree": (candidate[name]["reader"], served[name]["writer"]),
        }
        for refuses, (reader, writer) in ways.items():
            found.extend(
                f"{name}{value.path.removeprefix('#')}: {refuses} refuses it: {value.rule} {value.detail}"
                for value in unreadable_values(reader, writer)
            )
    return found


def check(commits: list[str], tree: Path) -> int:
    candidate = json.loads(tree.read_text(encoding="utf-8"))
    found: list[str] = []
    for commit in commits or _served():
        served = _at(commit)
        if served is None:
            print(f"shapes: {commit} has no {SHAPES}, so no build of it reads a shape")
            continue
        found.extend(f"shapes: {commit[:12]}: {line}" for line in unreadable(served, candidate))
    for line in found:
        print(line, file=sys.stderr)
    if found:
        print(
            "\nA value that a build which serves cannot read was written. Read it first: "
            "release a build that reads it, with ReadOnly on the value or read_only on the "
            "kind or failure. Write it in a later release, once every serving build reads it. "
            "If main already reads it, your copy of origin is old: fetch origin, and check "
            "again. docs/adr/template/0035.",
            file=sys.stderr,
        )
    return 1 if found else 0


def main() -> None:
    match sys.argv[1:]:
        case ["export", destination]:
            Path(destination).write_text(json.dumps(shapes(), indent=2, sort_keys=True) + "\n")
        case ["check", *commits]:
            raise SystemExit(check(commits, BACKEND.parent / SHAPES))
        case _:
            print(
                "usage: shapes.py export <path> | shapes.py check [<commit> ...]", file=sys.stderr
            )
            raise SystemExit(2)


if __name__ == "__main__":
    main()
