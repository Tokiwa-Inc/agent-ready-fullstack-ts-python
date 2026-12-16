"""A module that reads stored values, through a call that `tests/shapes/reads.py` names, builds
each model that a `Location` reads only through that location. So each read keeps what this
build does not know, and each read has a shape. `docs/adr/template/0035` and
`docs/adr/template/0036`."""

import ast
from importlib import import_module
from typing import Final

from app.models import tasks as models
from app.models.tasks import Task
from app.shapes import located
from tests.shapes.reads import READS
from tests.source import APP, Module, modules

BUILDERS: Final = frozenset(
    {
        "TypeAdapter",
        "model_validate",
        "model_validate_json",
        "model_validate_strings",
        "model_construct",
        "model_copy",
        "validate_python",
        "validate_json",
        "validate_strings",
        "from_storage",
    }
)
"""The calls that build a model from raw values, or skip its validation, whatever the model: a
`TypeAdapter` that another module made is read here through `validate_python` and the rest."""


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


def _located_models() -> list[object]:
    return [model for held in located().values() for model in (held.writer, *held.read_as)]


def _built_outside_a_location(
    tree: ast.AST, namespace: dict[str, object], read: list[object]
) -> list[int]:
    def named(node: ast.expr) -> object:
        if isinstance(node, ast.Name):
            return namespace.get(node.id)
        if isinstance(node, ast.Attribute):
            held = named(node.value)
            return None if held is None else getattr(held, node.attr, None)
        return None

    def builds(call: ast.Call) -> bool:
        if _called(call) in BUILDERS:
            return True
        target = named(call.func)
        return any(target is model for model in read)

    return [call.lineno for call in _calls(tree) if builds(call)]


def _namespace(module: Module) -> dict[str, object]:
    dotted = module.path.relative_to(APP.parent).with_suffix("").as_posix().replace("/", ".")
    return vars(import_module(dotted))


def test_a_module_that_reads_rows_builds_a_located_model_only_through_its_location() -> None:
    read = _located_models()
    built = [
        f"{module.path.relative_to(APP.parent)}:{line}"
        for module in modules()
        if _reads_rows(module)
        for line in _built_outside_a_location(module.tree, _namespace(module), read)
    ]

    assert built == [], (
        f"{built} build a model that a Location reads, or build any model from raw values, in a "
        f"module that reads rows. Read it through its location, as LOCATION.read(value), so the "
        f"read keeps each value that a later build wrote."
    )


def test_the_modules_that_read_rows_include_the_postgres_substrate() -> None:
    reading = {module.path.name for module in modules() if _reads_rows(module)}

    assert {"pg.py", "pg_jobs.py"} <= reading


def test_each_way_to_build_a_located_model_is_found() -> None:
    source = (
        "Task(id='1', title='a', done=False)\n"
        "Summary.model_validate(row)\n"
        "Task.model_construct()\n"
        "TypeAdapter(list[Task])\n"
        "task.model_copy(update=row)\n"
        "models.Task(**row)\n"
        "_TASKS.validate_json(row['body'])\n"
        "TASKS.read(row)\n"
        "Page(tasks=[])\n"
        "from_storage(_TASKS, row, 'tasks')\n"
    )
    namespace: dict[str, object] = {"Task": Task, "models": models}

    assert _built_outside_a_location(ast.parse(source), namespace, [Task]) == [
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        10,
    ]
