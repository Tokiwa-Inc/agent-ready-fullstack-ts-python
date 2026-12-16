"""What a test sends to one route. `tests/integration/filled.py` names it for each write route."""

from dataclasses import dataclass

from app.models.jobs import JsonObject


@dataclass(frozen=True)
class Sent:
    """A request to one route: the path that it sends to, and its JSON body, if any."""

    path: str
    body: JsonObject | None = None


def method_of(route: str) -> str:
    """The method of `route`: the word before its template, or `GET` for a template alone."""
    method, _, _ = route.rpartition(" ")
    return method or "GET"
