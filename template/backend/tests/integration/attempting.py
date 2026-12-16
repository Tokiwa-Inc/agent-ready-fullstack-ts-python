"""How the tests of what one attempt of a job does find each kind, check `attempts` against it, and
run one attempt. `tests/asks/test_attempts_ask_a_fixed_count.py` and
`tests/integration/test_attempts_read_a_fixed_count.py` run each attempt with it. The template
owns this module. `docs/adr/template/0037`."""

from collections.abc import Mapping

from app import units
from app.audit_events import acting_as
from app.models.jobs import JsonObject
from app.store.jobs import Handler, Kinds
from app.store.loads import loading
from tests.integration.filled import READS


def handlers_of(kinds: Kinds) -> dict[str, Handler]:
    """Each kind of `kinds` that this build runs, and its handler."""
    return {kind: handler for kind, handler in kinds.items() if isinstance(handler, Handler)}


def attempt_gaps(
    inputs: Mapping[str, JsonObject], every_kind: frozenset[str], not_attempted: Mapping[str, str]
) -> dict[str, list[str]]:
    """Each way that `attempts` in `tests/integration/filled.py` and `NOT_ATTEMPTED_YET` disagree
    with each kind that this build runs, `every_kind`. Each key says what to do."""
    found = {
        "Answer an input for each kind from attempts": every_kind
        - set(not_attempted)
        - set(inputs),
        "Remove each kind from NOT_ATTEMPTED_YET: attempts answers its input": set(inputs)
        & set(not_attempted),
        "Remove each kind from NOT_ATTEMPTED_YET: this build runs no such kind": set(not_attempted)
        - every_kind,
        "Answer no input for each from attempts: this build runs no such kind": set(inputs)
        - every_kind,
    }
    return {problem: sorted(kinds) for problem, kinds in found.items() if kinds}


async def attempt(kind: str, handler: Handler, tenant_id: str, input: JsonObject) -> JsonObject:
    """The outcome of one attempt of `handler` on `input` in `tenant_id`, as a worker runs it: one
    unit of work named `job <kind>`, a scope of loaders, and the actor `READS`. The input passes
    through what a job stores. No claim is held, so no transaction holds one. Raises what the
    handler raises."""
    async with units.unit(lambda: f"job {kind}", reads_a_snapshot=False):
        with acting_as(READS), loading():
            return await handler(tenant_id, handler.written(input))
