"""The whole database, as data.

One statement per entry, so the schema is assertable without a Postgres to apply it to and
`make schema` is a `join`. Keys are four-digit and banded by table — `0010_tasks` and its
indexes, policies from `POLICY_BAND`, each `FORCE` from `FORCE_BAND`, the audit triggers from
`AUDIT_BAND`, repairs from `REPAIR_BAND` — so a new entry sorts where it belongs. `apply` runs
each entry once on each database, in key order, wherever its key sorts, so the key decides *when*
an entry runs and never *whether*. `docs/adr/template/0043`.

Each rule below exists because breaking it fails somewhere far from the edit:

- **Additive and idempotent.** Every entry carries `IF NOT EXISTS`, or is a catalog-guarded
  `DO` block, which is how a statement with no such spelling is made re-runnable at all. An
  entry runs again when the release step stops between the entry and its record, and
  `deploy/schema.sql` runs every entry each time it is applied.

- **Never edit a shipped entry.** `CREATE TABLE IF NOT EXISTS` skips *entirely* once the
  table exists, so a column added to a `CREATE` after that table was ever applied reaches no
  database that already had it. A column therefore lands **twice**: in its table's `CREATE`,
  which stays the whole truth about that table, and as an `ALTER TABLE … ADD COLUMN IF NOT
  EXISTS` repair entry keyed from `REPAIR_BAND`, never beside its table. Both statements are
  idempotent, so each is a no-op for the case the other covers.
  `test_every_repair_is_in_step_with_its_create` holds the pair together.
  `test_no_shipped_entry_body_has_changed` refuses the edited `CREATE` until its hash is
  re-recorded by hand in `.schema-baseline.json`, in the commit that adds the repair.

Statements are written **unqualified**; `conn.search_path_sql` selects the schema.
`0001_schema` is the one entry that names it, because the search path cannot select a schema
that does not exist yet.
"""

from app.store.conn import quote_ident, resolve_schema
from app.store.roles import APPEND_ONLY_TABLE, app_role

SCHEMA_ENTRY_KEY = "0001_schema"
"""The one entry that names the schema, and the one that has to run first."""

APPEND_ONLY_ENTRY_KEY = "0032_audit_events_append_only"
"""The entry that revokes `UPDATE` and `DELETE` on `audit_events` from the application role, once
on each database and in `deploy/schema.sql`. It runs after `0030_audit_events` creates the
table, on which the default privileges grant both. `writes_withheld_sql` in `app/store/roles.py`
withholds the same and more on each release step whose ledger holds no newer key. This entry
stays because a shipped key is never removed. `docs/adr/template/0017`."""

POLICY_BAND = 100
"""The key of the policy on the table at index `i` of `TENANT_TABLES` is `POLICY_BAND + i`."""

FORCE_BAND = 120
"""The key of the `FORCE` on the table at index `i` of `TENANT_TABLES` is `FORCE_BAND + i`."""

AUDIT_BAND = 140
"""The key of the audit triggers on the table at index `i` of `TENANT_TABLES` is
`AUDIT_BAND + i`. `audit_events` holds none, so its key is never used."""

AUDIT_FUNCTION_ENTRY_KEY = "0033_audit_row_change"
"""The entry that creates `audit_row_change`, which every audit trigger runs."""

VERSIONS_TABLE = "read_versions"
"""The table that holds the version of each source of each tenant: one row each, which a trigger
on the source sets to a new random value in the transaction that writes it. `docs/adr/template/0042`."""

VERSIONED_ENTRY_KEY = "0061_bump_read_version"
"""The entry that creates `bump_read_version`, which every version trigger runs."""

REPAIR_BAND = 200
"""Where an `ALTER TABLE … ADD COLUMN` goes. Above the table it repairs, so the table exists
by the time it runs, and grouped so a reader sees every repair in one place."""

APPLIED_ONCE_DDL = """CREATE TABLE IF NOT EXISTS applied_once (
  key         text PRIMARY KEY,
  applied_at  timestamptz NOT NULL DEFAULT now(),
  changes     text[]
)"""
"""The ledger. Created before the loop that writes to it, and by the same lock holder. `changes`
holds the empty array for each key. A build from 0.115.0 to 0.122.0 reads it for each key that it
does not carry, and refuses the database when it holds `NULL` or a table that the build creates."""

LEDGER_CHANGES_DDL = "ALTER TABLE applied_once ADD COLUMN IF NOT EXISTS changes text[]"
"""The repair of a ledger created before it held `changes`. Every `apply` runs it after
`APPLIED_ONCE_DDL`."""

SCHEMA: list[tuple[str, str]] = [
    (
        SCHEMA_ENTRY_KEY,
        "DO $app$\nBEGIN\n"
        "  IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = {schema_name}) THEN\n"
        "    CREATE SCHEMA {schema};\n"
        "  END IF;\nEND\n$app$",
    ),
    (
        "0010_tasks",
        """CREATE TABLE IF NOT EXISTS tasks (
  id          uuid PRIMARY KEY,
  tenant_id   text NOT NULL,
  -- Ordering is `seq`, not `created_at`: now() is transaction start time, so two rows
  -- inserted in one transaction tie on it and the list order becomes arbitrary.
  seq         bigserial NOT NULL,
  title       text NOT NULL,
  done        boolean NOT NULL DEFAULT false,
  created_at  timestamptz NOT NULL DEFAULT now(),
  -- An unset GUC reads as the empty string after a pool issues RESET ALL, so a row
  -- carrying one would be visible to every connection that had not set a tenant. The
  -- policy alone does not stop that; this does.
  CONSTRAINT tasks_tenant_id_not_empty CHECK (tenant_id <> \'\'),
  -- The target a child table\'s foreign key must name. REFERENCES tasks(id) alone lets a
  -- child row point at another tenant\'s parent.
  UNIQUE (id, tenant_id)
)""",
    ),
    (
        "0011_tasks_seq_idx",
        "CREATE UNIQUE INDEX IF NOT EXISTS tasks_seq_idx ON tasks (tenant_id, seq)",
    ),
    (
        "0030_audit_events",
        """CREATE TABLE IF NOT EXISTS audit_events (
  seq                   bigserial PRIMARY KEY,
  tenant_id             text NOT NULL,
  recorded_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
  actor_issuer          text NOT NULL,
  actor_subject         text NOT NULL,
  actor_name            text NOT NULL,
  on_behalf_of_issuer   text,
  on_behalf_of_subject  text,
  on_behalf_of_name     text,
  action                text,
  outcome               text
    CONSTRAINT audit_events_outcome_known CHECK (outcome IN (\'done\', \'absent\')),
  method                text,
  route                 text,
  status                smallint,
  resource_type         text,
  resource_ids          text[] NOT NULL,
  fields                text[] NOT NULL,
  request_id            text,
  trace_id              text,
  CONSTRAINT audit_events_tenant_id_not_empty CHECK (tenant_id <> \'\'),
  CONSTRAINT audit_events_action_known
    CHECK (action IN (\'read\', \'create\', \'update\', \'delete\')),
  CONSTRAINT audit_events_on_behalf_of_whole CHECK (
    (on_behalf_of_issuer IS NULL) = (on_behalf_of_subject IS NULL)
    AND (on_behalf_of_subject IS NULL) = (on_behalf_of_name IS NULL)
  ),
  CONSTRAINT audit_events_kind_whole CHECK (
    (method IS NULL) = (status IS NULL)
    AND (method IS NULL) = (route IS NULL)
    AND (action IS NULL) = (outcome IS NULL)
    AND (action IS NULL) = (resource_type IS NULL)
    AND (method IS NULL) = (action IS NOT NULL)
  )
)""",
    ),
    (
        "0031_audit_events_seq_idx",
        "CREATE UNIQUE INDEX IF NOT EXISTS audit_events_seq_idx ON audit_events (tenant_id, seq)",
    ),
    (
        APPEND_ONLY_ENTRY_KEY,
        "DO $app$\nBEGIN\n"
        "  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {app_role_name}) THEN\n"
        "    REVOKE UPDATE, DELETE ON audit_events FROM {app_role};\n"
        "  END IF;\nEND\n$app$",
    ),
    (
        "0032_require_actor",
        """CREATE OR REPLACE FUNCTION require_actor() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $actor$
BEGIN
  IF nullif(current_setting('app.actor_issuer', true), '') IS NULL
     OR nullif(current_setting('app.actor_subject', true), '') IS NULL THEN
    RAISE EXCEPTION 'a write to % names no actor', TG_TABLE_NAME
      USING HINT = 'Run the work inside app.audit_events.acting_as(actor).';
  END IF;
  RETURN NULL;
END
$actor$""",
    ),
    (
        AUDIT_FUNCTION_ENTRY_KEY,
        """CREATE OR REPLACE FUNCTION audit_row_change() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $audit$
DECLARE
  issuer text := nullif(current_setting('app.actor_issuer', true), '');
  subject text := nullif(current_setting('app.actor_subject', true), '');
  key text[];
  none constant text := '(SELECT NULL::jsonb AS r WHERE false)';
BEGIN
  IF issuer IS NULL OR subject IS NULL THEN
    RAISE EXCEPTION 'a write to % names no actor', TG_TABLE_NAME
      USING HINT = 'Run the work inside app.audit_events.acting_as(actor).';
  END IF;
  SELECT array_agg(a.attname::text ORDER BY k.ord) INTO key
    FROM pg_index i
    CROSS JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
    JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
   WHERE i.indrelid = TG_RELID AND i.indisprimary;
  IF key IS NULL THEN
    RAISE EXCEPTION '% has no primary key, so an audit event cannot name its rows', TG_TABLE_NAME;
  END IF;
  EXECUTE format($sql$
    WITH pairs AS (
      SELECT coalesce(a.r, b.r) ->> 'tenant_id' AS tenant,
             array_to_string(coalesce(a.id, b.id), ':') AS id,
             b.r AS before, a.r AS after
        FROM (SELECT r, ARRAY(SELECT r ->> k FROM unnest($1::text[]) AS k) AS id FROM %s) AS b
        FULL JOIN (SELECT r, ARRAY(SELECT r ->> k FROM unnest($1::text[]) AS k) AS id FROM %s) AS a
          ON a.id = b.id
    ), changed AS (
      SELECT DISTINCT p.tenant, f.name
        FROM pairs AS p CROSS JOIN jsonb_object_keys(coalesce(p.before, p.after)) AS f(name)
       WHERE (p.before -> f.name) IS DISTINCT FROM (p.after -> f.name)
    )
    INSERT INTO audit_events (tenant_id, actor_issuer, actor_subject, actor_name,
      on_behalf_of_issuer, on_behalf_of_subject, on_behalf_of_name, action, outcome,
      resource_type, resource_ids, fields, request_id, trace_id)
    SELECT p.tenant, $2, $3, coalesce(current_setting('app.actor_name', true), ''),
           nullif(current_setting('app.on_behalf_of_issuer', true), ''),
           nullif(current_setting('app.on_behalf_of_subject', true), ''),
           nullif(current_setting('app.on_behalf_of_name', true), ''),
           $4, 'done', $5, array_agg(p.id ORDER BY p.id),
           coalesce((SELECT array_agg(c.name ORDER BY c.name) FROM changed AS c
                      WHERE c.tenant = p.tenant), '{}'),
           nullif(current_setting('app.request_id', true), ''),
           nullif(current_setting('app.trace_id', true), '')
      FROM pairs AS p
     GROUP BY p.tenant
  $sql$,
    CASE WHEN TG_OP = 'INSERT' THEN none ELSE '(SELECT to_jsonb(o) AS r FROM old_rows AS o)' END,
    CASE WHEN TG_OP = 'DELETE' THEN none ELSE '(SELECT to_jsonb(n) AS r FROM new_rows AS n)' END)
  USING key, issuer, subject,
    CASE TG_OP WHEN 'INSERT' THEN 'create' WHEN 'UPDATE' THEN 'update' ELSE 'delete' END,
    TG_TABLE_NAME;
  RETURN NULL;
END
$audit$""",
    ),
    (
        "0040_job_claims",
        """CREATE TABLE IF NOT EXISTS job_claims (
  id          uuid PRIMARY KEY,
  tenant_id   text NOT NULL,
  kind        text NOT NULL,
  state       text NOT NULL DEFAULT 'ready'
    CONSTRAINT job_claims_state_known CHECK (state IN ('ready', 'running', 'ended')),
  token       uuid,
  lease_ends  timestamptz,
  attempts    integer NOT NULL DEFAULT 0,
  ready_at    timestamptz NOT NULL DEFAULT now(),
  key_digest bytea,
  CONSTRAINT job_claims_tenant_id_not_empty CHECK (tenant_id <> ''),
  CONSTRAINT job_claims_lease_whole CHECK (
    (state = 'running') = (token IS NOT NULL)
    AND (token IS NULL) = (lease_ends IS NULL)
  ),
  UNIQUE (id, tenant_id)
)""",
    ),
    (
        "0041_job_claims_ready_idx",
        "CREATE INDEX IF NOT EXISTS job_claims_ready_idx ON job_claims (ready_at)"
        " WHERE state = 'ready'",
    ),
    (
        "0042_job_claims_lease_idx",
        "CREATE INDEX IF NOT EXISTS job_claims_lease_idx ON job_claims (lease_ends)"
        " WHERE state = 'running'",
    ),
    (
        "0043_job_claims_ended_idx",
        "CREATE INDEX IF NOT EXISTS job_claims_ended_idx ON job_claims (ready_at)"
        " WHERE state = 'ended'",
    ),
    (
        "0050_jobs",
        """CREATE TABLE IF NOT EXISTS jobs (
  id                    uuid PRIMARY KEY,
  tenant_id             text NOT NULL,
  kind                  text NOT NULL,
  input                 jsonb NOT NULL,
  actor_issuer          text NOT NULL,
  actor_subject         text NOT NULL,
  actor_name            text NOT NULL,
  on_behalf_of_issuer   text,
  on_behalf_of_subject  text,
  on_behalf_of_name     text,
  state                 text NOT NULL DEFAULT 'pending'
    CONSTRAINT jobs_state_known CHECK (state IN ('pending', 'done', 'dead')),
  outcome               jsonb,
  failure               text,
  created_at            timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT jobs_tenant_id_not_empty CHECK (tenant_id <> ''),
  CONSTRAINT jobs_claim FOREIGN KEY (id, tenant_id) REFERENCES job_claims (id, tenant_id),
  CONSTRAINT jobs_ended_whole CHECK (
    (state = 'done') = (outcome IS NOT NULL)
    AND (state = 'dead') = (failure IS NOT NULL)
  ),
  CONSTRAINT jobs_on_behalf_of_whole CHECK (
    (on_behalf_of_issuer IS NULL) = (on_behalf_of_subject IS NULL)
    AND (on_behalf_of_subject IS NULL) = (on_behalf_of_name IS NULL)
  )
)""",
    ),
    (
        "0060_read_versions",
        """CREATE TABLE IF NOT EXISTS read_versions (
  tenant_id  text NOT NULL,
  source     text NOT NULL,
  version    uuid NOT NULL,
  CONSTRAINT read_versions_tenant_id_not_empty CHECK (tenant_id <> ''),
  PRIMARY KEY (tenant_id, source)
)""",
    ),
    (
        VERSIONED_ENTRY_KEY,
        """CREATE OR REPLACE FUNCTION bump_read_version() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $bump$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO read_versions (tenant_id, source, version)
    SELECT changed.tenant_id, TG_TABLE_NAME, gen_random_uuid()
      FROM (SELECT DISTINCT tenant_id FROM new_rows) AS changed
    ON CONFLICT (tenant_id, source) DO UPDATE SET version = gen_random_uuid();
  ELSIF TG_OP = 'DELETE' THEN
    INSERT INTO read_versions (tenant_id, source, version)
    SELECT changed.tenant_id, TG_TABLE_NAME, gen_random_uuid()
      FROM (SELECT DISTINCT tenant_id FROM old_rows) AS changed
    ON CONFLICT (tenant_id, source) DO UPDATE SET version = gen_random_uuid();
  ELSE
    INSERT INTO read_versions (tenant_id, source, version)
    SELECT changed.tenant_id, TG_TABLE_NAME, gen_random_uuid()
      FROM (SELECT tenant_id FROM old_rows UNION SELECT tenant_id FROM new_rows) AS changed
    ON CONFLICT (tenant_id, source) DO UPDATE SET version = gen_random_uuid();
  END IF;
  RETURN NULL;
END
$bump$""",
    ),
]
"""Idempotent, additive, one statement each, run in key order. `apply` runs each one whose key the
ledger lacks."""


def statements(schema: str | None = None) -> list[tuple[str, str]]:
    """`SCHEMA` with the schema and the application role filled in, sorted by key."""
    name = resolve_schema(schema)
    filled = {
        SCHEMA_ENTRY_KEY: {"schema": quote_ident(name), "schema_name": f"'{name}'"},
        APPEND_ONLY_ENTRY_KEY: {
            "app_role": quote_ident(app_role(name)),
            "app_role_name": f"'{app_role(name)}'",
        },
    }
    return sorted(
        (
            key,
            _once(key, sql)
            if key in AUDIT_HANDED_TO_ACTOR_CHECK
            else sql.format(**filled[key])
            if key in filled
            else sql,
        )
        for key, sql in SCHEMA
    )


def _once(key: str, sql: str) -> str:
    """`sql`, run only on a database whose ledger does not hold `key`."""
    quoted = "'" + sql.replace("'", "''") + "'"
    return (
        f"DO $once$ BEGIN IF NOT EXISTS (SELECT 1 FROM applied_once WHERE key = '{key}') "
        f"THEN EXECUTE {quoted}; END IF; END $once$"
    )


TENANT_GUC = "app.tenant_id"
"""The connection setting every policy reads.

Fixed rather than derived from the schema name: it is a property of the *connection*, and one
connection serves one tenant no matter how many schemas it can reach. Unset it reads as NULL,
and after a transaction that set it ends it reads as the empty string. Neither matches any row --
NULL because nothing equals NULL, and the empty string because `tasks_tenant_id_not_empty`
refuses to store one.
"""

ACTING_GUCS: tuple[str, ...] = (
    "app.actor_issuer",
    "app.actor_subject",
    "app.actor_name",
    "app.on_behalf_of_issuer",
    "app.on_behalf_of_subject",
    "app.on_behalf_of_name",
    "app.request_id",
    "app.trace_id",
)
"""The connection settings `audit_row_change` reads: who acts, and in which request and trace.
Empty reads as unset. A write with no actor issuer or subject is refused."""

TENANT_TABLES: tuple[str, ...] = ("tasks", "audit_events", "jobs", VERSIONS_TABLE)
"""Every table holding tenant data. Two tables are deliberately absent. `applied_once` is the
ledger: the schema version is not anybody's data, and a policy on it would hide the ledger from
the role whose only job is to read it. `job_claims` holds what a worker reads to claim the next
job of any tenant: no input and no outcome, which are in `jobs`. `docs/adr/template/0027`."""


def _policy_sql(table: str) -> str:
    """One `FOR ALL` policy, created once -- Postgres has no `CREATE POLICY IF NOT EXISTS`.

    `WITH CHECK` is spelled out even though it is redundant here. With `FOR ALL` and a `USING`
    clause, Postgres applies `USING` to new rows as well, so removing this line changes
    nothing today -- verified by removing it and watching the whole isolation suite still
    pass. It is written because it stops being redundant the moment somebody splits the policy
    per command or narrows `USING`, and a policy whose two expressions disagree is exactly
    where a tenant inserts a row it cannot then read: a corruption that reports itself as
    success.

    Not scoped `TO <schema>_app`. Naming a role here would drag role names into the migration
    and make it require the roles to exist; with one application role there is nothing for the
    planner to skip, which is the only thing that scoping buys.
    """
    name = f"{table}_tenant_isolation"
    scope = f"tenant_id = current_setting('{TENANT_GUC}', true)"
    return (
        "DO $app$\nBEGIN\n"
        "  IF NOT EXISTS (SELECT 1 FROM pg_policies\n"
        "                 WHERE schemaname = current_schema()\n"
        f"                   AND tablename = '{table}'\n"
        f"                   AND policyname = '{name}') THEN\n"
        f"    CREATE POLICY {name} ON {table} FOR ALL\n"
        f"      USING ({scope})\n"
        f"      WITH CHECK ({scope});\n"
        "  END IF;\nEND\n$app$"
    )


def _force_sql(table: str) -> str:
    """`FORCE` as well as `ENABLE`, or the policy is inert for the table's owner.

    A table's owner bypasses its own policies by default, and on a database where an ordinary
    role applied the schema that owner is also the role querying it. `ENABLE` alone therefore
    reads every row, silently, with nothing anywhere reporting a problem.
    """
    return f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY"


AUDITED_WRITES: tuple[tuple[str, str], ...] = (
    ("insert", "NEW TABLE AS new_rows"),
    ("update", "OLD TABLE AS old_rows NEW TABLE AS new_rows"),
    ("delete", "OLD TABLE AS old_rows"),
)
"""Each write an audit trigger records, and the rows it hands `audit_row_change`. Each write has
a trigger of its own."""


UNAUDITED_TABLES: tuple[str, ...] = (APPEND_ONLY_TABLE, VERSIONS_TABLE)
"""The tenant tables with no audit trigger: the audit events themselves, and the versions a trigger
writes beside each audited write."""

VERSIONED_TABLES: tuple[str, ...] = ("tasks",)
"""Each table whose writes change its version in `read_versions`, under its own name as the
source. A table joins when a conditional part reads it."""

VERSION_BAND = 160
"""The key of the version triggers on the table at index `i` of `VERSIONED_TABLES` is
`VERSION_BAND + i`."""


def version_sql(table: str) -> str:
    """The version triggers on `table`: one statement-level trigger for each of `AUDITED_WRITES`,
    each created once. Each statement gives `table` a new random version for each tenant whose
    rows it wrote, in the transaction that wrote them. A value is never used twice, so a database
    restored or reset cannot answer an old version again."""
    creates = "".join(
        "  IF NOT EXISTS (SELECT 1 FROM pg_trigger\n"
        f"                 WHERE tgrelid = '{table}'::regclass\n"
        f"                   AND tgname = '{table}_version_{write}') THEN\n"
        f"    CREATE TRIGGER {table}_version_{write} AFTER {write.upper()} ON {table}\n"
        f"      REFERENCING {rows} FOR EACH STATEMENT EXECUTE FUNCTION bump_read_version();\n"
        "  END IF;\n"
        for write, rows in AUDITED_WRITES
    )
    return f"DO $app$\nBEGIN\n{creates}END\n$app$"


def audit_sql(table: str) -> str:
    """The audit triggers on `table`: one statement-level trigger for each of `AUDITED_WRITES`,
    each created once. Each statement records one audit event for each tenant whose rows it
    wrote, in the transaction that wrote them, and is refused when no actor is set."""
    creates = "".join(
        "  IF NOT EXISTS (SELECT 1 FROM pg_trigger\n"
        f"                 WHERE tgrelid = '{table}'::regclass\n"
        f"                   AND tgname = '{table}_audit_{write}') THEN\n"
        f"    CREATE TRIGGER {table}_audit_{write} AFTER {write.upper()} ON {table}\n"
        f"      REFERENCING {rows} FOR EACH STATEMENT EXECUTE FUNCTION audit_row_change();\n"
        "  END IF;\n"
        for write, rows in AUDITED_WRITES
    )
    return f"DO $app$\nBEGIN\n{creates}END\n$app$"


SCHEMA.extend(
    (f"{POLICY_BAND + i:04d}_{t}_policy", _policy_sql(t)) for i, t in enumerate(TENANT_TABLES)
)
SCHEMA.extend(
    (f"{FORCE_BAND + i:04d}_{t}_force", _force_sql(t)) for i, t in enumerate(TENANT_TABLES)
)
ACTOR_CHECKED_TABLES: tuple[str, ...] = ("jobs",)
"""The tenant tables whose inserts and updates record no audit event and still need an actor: the
queue of work, which no person owns. A delete is recorded, because it destroys what the row held.
The request and the rows the work writes are recorded too."""

ACTOR_CHECKED_WRITES: tuple[str, ...] = ("insert", "update")
"""Each write of a table of `ACTOR_CHECKED_TABLES` that records no audit event."""

AUDIT_HANDED_TO_ACTOR_CHECK = frozenset(
    f"{AUDIT_BAND + TENANT_TABLES.index(table):04d}_{table}_audit" for table in ACTOR_CHECKED_TABLES
)
"""The entries that gave each table of `ACTOR_CHECKED_TABLES` its audit triggers. Each runs once,
so that no later migrate gives a table back the triggers that its actor entry removed."""


def actor_check_sql(table: str) -> str:
    """Replace the audit triggers of `ACTOR_CHECKED_WRITES` on `table` with triggers that run
    `require_actor`."""
    switches = "".join(
        "  IF NOT EXISTS (SELECT 1 FROM pg_trigger\n"
        f"                 WHERE tgrelid = '{table}'::regclass\n"
        f"                   AND tgname = '{table}_actor_{write}') THEN\n"
        f"    CREATE TRIGGER {table}_actor_{write} AFTER {write.upper()} ON {table}\n"
        "      FOR EACH STATEMENT EXECUTE FUNCTION require_actor();\n"
        "  END IF;\n"
        "  IF EXISTS (SELECT 1 FROM pg_trigger\n"
        f"             WHERE tgrelid = '{table}'::regclass\n"
        f"               AND tgname = '{table}_audit_{write}') THEN\n"
        f"    DROP TRIGGER {table}_audit_{write} ON {table};\n"
        "  END IF;\n"
        for write in ACTOR_CHECKED_WRITES
    )
    return f"DO $app$\nBEGIN\n{switches}END\n$app$"


SCHEMA.extend(
    (f"{AUDIT_BAND + i:04d}_{t}_audit", audit_sql(t))
    for i, t in enumerate(TENANT_TABLES)
    if t not in UNAUDITED_TABLES
)
"""Each table is created, then given its policy, then forced, then audited, in key order.
`UNAUDITED_TABLES` are not audited."""

SCHEMA.extend(
    (f"{VERSION_BAND + i:04d}_{t}_version", version_sql(t)) for i, t in enumerate(VERSIONED_TABLES)
)

SCHEMA.extend(
    [
        (
            "0200_audit_events_outcome",
            "ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS outcome text NOT NULL DEFAULT 'done'"
            " CONSTRAINT audit_events_outcome_known CHECK (outcome IN ('done', 'absent'))",
        ),
        (
            "0201_audit_events_method",
            "ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS method text",
        ),
        (
            "0202_audit_events_route",
            "ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS route text",
        ),
        (
            "0203_audit_events_status",
            "ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS status smallint",
        ),
        (
            "0204_audit_events_action_optional",
            "ALTER TABLE audit_events ALTER COLUMN action DROP NOT NULL",
        ),
        (
            "0205_audit_events_outcome_optional",
            "ALTER TABLE audit_events ALTER COLUMN outcome DROP NOT NULL",
        ),
        (
            "0206_audit_events_outcome_no_default",
            "ALTER TABLE audit_events ALTER COLUMN outcome DROP DEFAULT",
        ),
        (
            "0207_audit_events_resource_type_optional",
            "ALTER TABLE audit_events ALTER COLUMN resource_type DROP NOT NULL",
        ),
        (
            "0208_audit_events_kind_whole",
            "DO $app$\nBEGIN\n"
            "  IF NOT EXISTS (SELECT 1 FROM pg_constraint\n"
            "                 WHERE conrelid = 'audit_events'::regclass\n"
            "                   AND conname = 'audit_events_kind_whole') THEN\n"
            "    ALTER TABLE audit_events ADD CONSTRAINT audit_events_kind_whole CHECK (\n"
            "      (method IS NULL) = (status IS NULL)\n"
            "      AND (method IS NULL) = (route IS NULL)\n"
            "      AND (action IS NULL) = (outcome IS NULL)\n"
            "      AND (action IS NULL) = (resource_type IS NULL)\n"
            "      AND (method IS NULL) = (action IS NOT NULL)\n"
            "    );\n"
            "  END IF;\nEND\n$app$",
        ),
        (
            "0209_job_claims_digest",
            "ALTER TABLE job_claims ADD COLUMN IF NOT EXISTS key_digest bytea",
        ),
        (
            "0210_job_claims_once_per",
            "CREATE UNIQUE INDEX IF NOT EXISTS job_claims_once_per_key"
            " ON job_claims (tenant_id, kind, key_digest)"
            " WHERE state = 'ready' AND key_digest IS NOT NULL",
        ),
    ]
)
"""The repairs, keyed above the policies so the list stays in the order it is applied."""

SCHEMA.extend((f"0250_{t}_actor_check", actor_check_sql(t)) for t in ACTOR_CHECKED_TABLES)
