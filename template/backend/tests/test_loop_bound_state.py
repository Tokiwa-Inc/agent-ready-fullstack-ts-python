"""No module of `app/` keeps an asyncio primitive for the life of the process. A primitive belongs
to the event loop that first uses it, and a process of the suite runs many loops. A module may
keep them in a `WeakValueDictionary`, which holds each one only while a caller holds or awaits it."""

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Final

import pytest

from tests.source import APP, modules

PRIMITIVES: Final = frozenset(
    {
        "Barrier",
        "BoundedSemaphore",
        "Condition",
        "Event",
        "LifoQueue",
        "Lock",
        "PriorityQueue",
        "Queue",
        "Semaphore",
    }
)


def _runs_now(node: ast.AST) -> Iterator[ast.AST]:
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, ast.Lambda):
            yield from _runs_now(child)


def _makes_one(value: ast.AST, holders: frozenset[str]) -> bool:
    for node in _runs_now(value):
        match node:
            case ast.Call(func=ast.Attribute(value=ast.Name(id="asyncio"), attr=name)):
                if name in PRIMITIVES:
                    return True
            case ast.Call(func=ast.Name(id=name)):
                if name in holders:
                    return True
            case _:
                pass
    return False


def holders_in(tree: ast.Module) -> frozenset[str]:
    """Each class of `tree` whose constructor makes a primitive."""
    return frozenset(
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        and any(
            isinstance(one, ast.FunctionDef)
            and one.name in {"__init__", "__post_init__"}
            and _makes_one(one, frozenset())
            for one in node.body
        )
    )


def _named(path: Path) -> str:
    return ".".join(path.relative_to(APP.parent).with_suffix("").parts).removesuffix(".__init__")


def _holders_seen(tree: ast.Module, held: Mapping[str, frozenset[str]]) -> frozenset[str]:
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name in held.get(node.module or "", frozenset())
    }
    return holders_in(tree) | imported


def _kept(body: list[ast.stmt]) -> Iterator[tuple[list[ast.expr], ast.expr]]:
    for one in body:
        match one:
            case ast.ClassDef():
                yield from _kept(one.body)
            case ast.Assign(targets=targets, value=value):
                yield targets, value
            case ast.AnnAssign(target=target, value=ast.expr() as value):
                yield [target], value
            case _:
                pass


def _is_weak(value: ast.expr) -> bool:
    match value:
        case ast.Call(func=ast.Attribute(attr="WeakValueDictionary")):
            return True
        case _:
            return False


def kept_primitives(tree: ast.Module, holders: frozenset[str]) -> list[int]:
    """The line of each place where `tree` keeps a primitive for the life of the process."""
    lines = [value.lineno for _, value in _kept(tree.body) if _makes_one(value, holders)]
    strong = {
        target.id
        for targets, value in _kept(tree.body)
        for target in targets
        if isinstance(target, ast.Name) and not _is_weak(value)
    }
    for node in ast.walk(tree):
        match node:
            case ast.Call(
                func=ast.Attribute(value=ast.Name(id=name), attr="setdefault"), args=[_, value]
            ) if name in strong and _makes_one(value, holders):
                lines.append(node.lineno)
            case ast.Assign(targets=[ast.Subscript(value=ast.Name(id=name))], value=value) if (
                name in strong and _makes_one(value, holders)
            ):
                lines.append(node.lineno)
            case _:
                pass
    return sorted(lines)


def test_no_module_keeps_a_primitive_for_the_life_of_the_process() -> None:
    held = {_named(module.path): holders_in(module.tree) for module in modules()}

    keeping = [
        f"{module.path.relative_to(APP)}:{line}"
        for module in modules()
        for line in kept_primitives(module.tree, _holders_seen(module.tree, held))
    ]

    assert keeping == [], (
        f"{keeping} keep an asyncio primitive for the life of the process. Make it where the work "
        "that uses it starts, or keep it in a `weakref.WeakValueDictionary`."
    )


@pytest.mark.parametrize(
    "source",
    [
        "LOCK = asyncio.Lock()",
        "class One:\n    ready: ClassVar[asyncio.Event] = asyncio.Event()",
        "class Held:\n    def __init__(self):\n        self.lock = asyncio.Lock()\nHELD = Held()",
        "LOCKS = {}\ndef lock(key):\n    return LOCKS.setdefault(key, asyncio.Lock())",
        "LOCKS = {}\ndef lock(key):\n    LOCKS[key] = asyncio.Lock()",
    ],
)
def test_the_check_finds_each_way_to_keep_one(source: str) -> None:
    tree = ast.parse(source)

    assert kept_primitives(tree, holders_in(tree)) != []


@pytest.mark.parametrize(
    "source",
    [
        "LOCKS = weakref.WeakValueDictionary()\ndef lock(key):\n    return LOCKS.setdefault(key, asyncio.Lock())",
        "class One:\n    slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))",
        "async def work():\n    lock = asyncio.Lock()",
    ],
)
def test_the_check_passes_a_primitive_with_a_bounded_life(source: str) -> None:
    tree = ast.parse(source)

    assert kept_primitives(tree, holders_in(tree)) == []
