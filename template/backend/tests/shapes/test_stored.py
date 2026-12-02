"""A module that reads rows builds each model through `app.shapes.stored`, so this build reads
from storage each value that `ReadOnly` names. `docs/adr/template/0035`."""

import ast
from importlib import import_module
from typing import Final

from pydantic import BaseModel

from app.models import Task
from tests.source import APP, Module, modules

READS: Final = frozenset({"fetch", "fetchrow", "fetchval", "fetch_page"})
"""The calls that read rows."""

BUILDERS: Final = frozenset(
    {
        "TypeAdapter",
        "model_validate",
        "model_validate_json",
        "model_validate_strings",
        "model_construct",
        "model_copy",
    }
)
"""The calls, other than a model's class, that build a model."""


def _called(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _calls(tree: ast.AST) -> list[ast.Call]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)]


def _reads_rows(module: Module) -> bool:
    return any(_called(call) in READS for call in _calls(module.tree))


def _built_outside_stored(tree: ast.AST, namespace: dict[str, object]) -> list[int]:
    def builds(call: ast.Call) -> bool:
        named = namespace.get(call.func.id) if isinstance(call.func, ast.Name) else None
        is_model = isinstance(named, type) and issubclass(named, BaseModel)
        return is_model or _called(call) in BUILDERS

    return [call.lineno for call in _calls(tree) if builds(call)]


def _namespace(module: Module) -> dict[str, object]:
    dotted = module.path.relative_to(APP.parent).with_suffix("").as_posix().replace("/", ".")
    return vars(import_module(dotted))


def test_a_module_that_reads_rows_builds_each_model_through_stored() -> None:
    built = [
        f"{module.path.relative_to(APP.parent)}:{line}"
        for module in modules()
        if _reads_rows(module)
        for line in _built_outside_stored(module.tree, _namespace(module))
    ]

    assert built == [], (
        f"{built} build a model in a module that reads rows. Build it with "
        f"app.shapes.stored(Model, value), so this build reads each value that ReadOnly names."
    )


def test_the_modules_that_read_rows_include_the_postgres_substrate() -> None:
    reading = {module.path.name for module in modules() if _reads_rows(module)}

    assert {"pg.py", "pg_jobs.py"} <= reading


def test_each_way_to_build_a_model_is_found() -> None:
    source = (
        "Task(id='1', title='a', done=False)\n"
        "Task.model_validate(row)\n"
        "Task.model_construct()\n"
        "task.model_copy(update=row)\n"
        "TypeAdapter(Task)\n"
        "stored(Task, row)\n"
    )

    assert _built_outside_stored(ast.parse(source), {"Task": Task}) == [1, 2, 3, 4, 5]
