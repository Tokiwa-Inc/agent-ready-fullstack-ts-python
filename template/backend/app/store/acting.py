"""Who acts on the rows a connection writes, as the settings `audit_row_change` reads.

Each transaction of a store sets the tenant and acting GUCs locally with `SET LOCAL` and literal
quoting in one statement without parameters. `docs/adr/template/0017`, `0039`.
"""

from collections.abc import Sequence
from typing import Final

from app.identity.shared import Actor
from app.store.conn import Setting, local_setting_sql, quote_literal
from app.store.ddl import ACTING_GUCS, TENANT_GUC

MIGRATION_ACTOR: Final = Actor(issuer="release", subject="migrate", name="The release step")
"""Who `make migrate` and `deploy/schema.sql` act as. A row an entry writes is recorded under it."""


def acting(actor: Actor | None, request_id: str | None, trace_id: str | None) -> tuple[str, ...]:
    """The values `local_tenant_and_acting_sql` and `MIGRATION_ACTING_SQL` bind in the order of
    `ACTING_GUCS`: empty for each one not known."""
    acted_for = None if actor is None else actor.on_behalf_of
    named = {
        "app.actor_issuer": "" if actor is None else actor.issuer,
        "app.actor_subject": "" if actor is None else actor.subject,
        "app.actor_name": "" if actor is None else actor.name,
        "app.on_behalf_of_issuer": "" if acted_for is None else acted_for.issuer,
        "app.on_behalf_of_subject": "" if acted_for is None else acted_for.subject,
        "app.on_behalf_of_name": "" if acted_for is None else acted_for.name,
        "app.request_id": "" if request_id is None else request_id,
        "app.trace_id": "" if trace_id is None else trace_id,
    }
    return tuple(named[name] for name in ACTING_GUCS)


def tenant_and_acting(tenant_id: str, values: Sequence[str]) -> list[Setting]:
    """The tenant setting, then each of `ACTING_GUCS` with its value in `values`."""
    return list(zip((TENANT_GUC, *ACTING_GUCS), (tenant_id, *values), strict=True))


def local_tenant_and_acting_sql(
    tenant_id: str,
    values: Sequence[str],
    *,
    prefix: Sequence[str] = (),
) -> str:
    """One `; `-joined `SET LOCAL` script setting optional prefix GUCs, tenant, and acting."""
    statements = [
        *prefix,
        *(
            local_setting_sql(name, value)
            for name, value in zip((TENANT_GUC, *ACTING_GUCS), (tenant_id, *values), strict=True)
        ),
    ]
    return "; ".join(statements)


MIGRATION_ACTING_SQL: Final = "SELECT " + ", ".join(
    f"set_config('{name}', {quote_literal(value)}, false)"
    for name, value in zip(ACTING_GUCS, acting(MIGRATION_ACTOR, None, None), strict=True)
)
"""Session acting setup for `MIGRATION_ACTOR` in `deploy/schema.sql`, with no parameters."""
