"""Each part names the stored sources it reads, so a server event about a source reads each such
part again. `NOT_SOURCED_YET` names each part that does not yet. `docs/adr/template/0030`."""

from typing import Any

import pytest

from app.main import create_app
from app.reads import sources
from tests.integration.filled import NOT_SOURCED_YET


def parts() -> dict[str, Any]:
    spec = create_app().openapi()
    return {
        f"GET {path}": operations["get"]
        for path, operations in spec["paths"].items()
        if operations.get("get", {}).get("x-part") is True
    }


def test_each_part_names_its_sources_or_is_listed() -> None:
    unsourced = [
        route
        for route, operation in parts().items()
        if not operation.get("x-source") and route not in NOT_SOURCED_YET
    ]

    assert unsourced == [], (
        "Name the stored sources of each part: openapi_extra=PART | sources(...). Or name the "
        "part in NOT_SOURCED_YET with a reason.\n" + "\n".join(unsourced)
    )


def test_not_sourced_yet_names_only_parts_with_no_source() -> None:
    found = parts()

    assert [route for route in NOT_SOURCED_YET if route not in found] == []
    assert [route for route in NOT_SOURCED_YET if found[route].get("x-source")] == []
    assert [route for route, reason in NOT_SOURCED_YET.items() if not reason.strip()] == []


def test_only_a_part_names_its_sources() -> None:
    spec = create_app().openapi()
    named = [
        f"{method.upper()} {path}"
        for path, operations in spec["paths"].items()
        for method, operation in operations.items()
        if "x-source" in operation and not (method == "get" and operation.get("x-part") is True)
    ]

    assert named == [], f"only a part names x-source, so a server event reads it: {named}"


@pytest.mark.parametrize("names", [(), ("tasks", "tasks")])
def test_a_part_names_each_source_once_and_at_least_one(names: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="each of its sources once"):
        sources(*names)
