"""Nothing in `app/models/` imports upward, and the package imports nothing.
`docs/adr/template/0007`."""

import ast
from pathlib import Path

import pytest

from tests.models.layers import LAYERS

PACKAGE = Path(__file__).resolve().parents[2] / "app" / "models"

THE_PACKAGE = "__init__"
"""What `import app.models` reaches from inside the package. Never below anything: a module
importing it names no shape, so it is a mistake."""


def _modules() -> list[str]:
    return sorted(path.stem for path in PACKAGE.glob("*.py") if path.stem != THE_PACKAGE)


def _imports_of(module: str) -> set[str]:
    tree = ast.parse((PACKAGE / f"{module}.py").read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        if node.module == "app.models":
            found.add(THE_PACKAGE)
        elif node.module.startswith("app.models."):
            found.add(node.module.removeprefix("app.models."))
    return found


def test_the_layers_named_here_are_the_modules_that_exist() -> None:
    """A module added without a line above is a module under no rule at all."""
    assert _modules() == sorted(LAYERS)


@pytest.mark.parametrize("module", sorted(LAYERS))
def test_a_module_imports_only_from_below_it(module: str) -> None:
    crossed = sorted(_imports_of(module) - LAYERS[module])

    assert crossed == [], (
        f"app/models/{module}.py imports {crossed}, which is not below it. Either move the "
        f"shape it needs down a layer, or widen LAYERS and say why the layering changed."
    )


def test_the_layering_is_acyclic() -> None:
    """`LAYERS` describes no cycle, however long."""
    for module in LAYERS:
        reached: set[str] = set()
        pending = [module]
        while pending:
            for below in LAYERS[pending.pop()] - reached:
                reached.add(below)
                pending.append(below)
        assert module not in reached, (
            f"{module} reaches itself through {sorted(reached)}. One of those lines has to move "
            f"down, or the layering it describes is not a layering."
        )
