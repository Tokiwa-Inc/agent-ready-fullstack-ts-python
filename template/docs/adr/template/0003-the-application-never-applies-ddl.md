# 0003. The application never applies DDL, and it serves beside a newer entry

Date: 2026-10-05

## Status

Accepted.

## Context

Postgres checks privilege before existence. For a role without `CREATE`,
`CREATE TABLE IF NOT EXISTS` on a table that already exists fails with
`permission denied for schema`. An application with least privilege therefore cannot run DDL at
startup at all. It needs a path that only reads.

An application that can apply DDL can drop the tables when an attacker controls it. The process
most exposed to the internet must not hold that credential. A separation that depends on nobody
making a mistake is not a separation.

When a database carries an entry that this build does not know, a newer release migrated it. A
rolling deploy runs the release step first, so every deploy that adds an entry has a window in
which the previous build serves that database. An exact match refuses every such window, and a
project then asserts compatibility by hand to get past it. One project generated from this
template did that with a digest of its schema and a list of digests that may serve. The digest
changed far more often than the schema, and the list stopped its releases three times in two days.

From 0.115.0 to 0.122.0, the template read each entry's SQL for the tables it changes, and a
build refused a newer entry that changes a table the build creates. The form of a statement does
not say what an older build reads and writes. On 2026-12-04 that project added a nullable column
with a `CHECK` to a table that the older build writes. The reading said the entry changes the
table, so the older build refused the database, and every release stopped for about two hours.
The older build never writes the column, and a null passes the `CHECK`. `make shapes-check` had
already passed the change:
[0035](0035-every-place-that-one-build-writes-and-another-reads-has-a-location-and-a-shape.md) and
[0036](0036-a-build-keeps-a-stored-value-it-does-not-know-and-leaves-it-alone.md) compare what one
build writes with what the other reads. Two mechanisms answered one question, and they disagreed.

## Decision

- Two database roles carry the split. `app/store/roles.py` emits them into `deploy/roles.sql`.
  - `<schema>_owner` owns the schema and every table, and applies the DDL. It is `NOLOGIN`, so
    nothing serves traffic as it.
  - `<schema>_app` is the role the application connects as. It holds DML only: no `CREATE`, no
    `BYPASSRLS`.
- The application role cannot write the ledger, `applied_once`. `writes_withheld_sql` in
  `app/store/roles.py` revokes the write. `apply` runs it after the last entry, because the ledger
  does not exist before the first migration. `deploy/schema.sql` ends with it, and
  `deploy/roles.sql` ends with it after its own grants. The role that verifies the schema
  cannot forge its own answer.
  `test_the_application_role_cannot_rewrite_the_ledger` and
  `test_applying_the_roles_again_does_not_give_the_ledger_back` hold this.
- The release step applies the schema. It is `make migrate`, which runs `python -m app.migrate`,
  and something that is not the web process runs it.
- `app/migrate.py` is the only reader of `DATABASE_OWNER_URL`. `wiring.build()` raises
  `OwnerCredentialVisible` when the application can see that variable.
- `check` and `apply` in `app/store/migrate.py` are two functions, not one function with a mode.
  The lifespan calls `Database.check()` before the first request. Only `app/migrate.py` calls
  `apply`.
- `check` raises `SchemaBehindError` when the ledger lacks an entry this build carries: the
  columns this build names may not exist.
- **A newer entry passes.** `check` accepts a key that the ledger holds and this build does not
  carry. `Checked.newer` names each one, and the `serving` log line reports them. `make
  shapes-check` decides before the merge whether the older build reads and writes what the newer
  one leaves, and `devtools/upgrade-check.sh` tests it after the merge.
- The ledger keeps the column `changes`, and every `apply` sets it to the empty array for each key.
  A build from 0.115.0 to 0.122.0 reads the column for each newer key, and refuses `NULL` or a
  table that it creates. A later release drops the column, once no such build serves.
- `apply` runs over a newer entry, so a rollback runs the older release step. `apply` reads the
  ledger under the migration lock. Where the ledger holds a newer entry, `apply` leaves the writes
  withheld from the application role as the newer release step left them. An older build
  withholds fewer writes than a newer one.
- The comparison is the set of applied keys. `apply` runs each entry that the ledger lacks, under
  an advisory lock: [0043](0043-the-release-step-runs-each-entry-once.md). A key decides the order
  in which an entry runs, never whether it runs.
- `known_version` and `schema_version` report the highest key, for `make migrate` to print. No
  decision reads them.
- Migrations are additive. `tests/store/test_schema.py::test_every_entry_is_additive` refuses
  `DROP TABLE`, `DROP COLUMN`, `ALTER COLUMN ... TYPE`, `RENAME`, and
  `ALTER TABLE ... ADD COLUMN ... NOT NULL` with no `DEFAULT` or `GENERATED` value. They prevent a
  half-finished deploy from leaving a schema that no build can read or write.
- A shipped entry is never edited or removed. `backend/.schema-baseline.json` records a hash of
  each entry body, and `test_no_shipped_entry_body_has_changed` refuses an edit or a removal in
  the gate. `merged_baseline` in `backend/devtools/schema.py` keeps the recorded hash and refuses
  a removed key, so `make schema` cannot hide the change. The only way past is a hand edit to the
  baseline, in a diff that somebody reads.
- `_become_owner` issues `SET ROLE <schema>_owner` when that role exists and the connecting role
  is a member of it. Roles are cluster-wide, so existence alone says nothing about this database.
  `_MAY_SET_ROLE` nests the two tests in `CASE`, because SQL does not promise to evaluate `AND`
  in order, and `pg_has_role` raises on a role that does not exist.
- Where `SET ROLE` is not possible, `apply` runs as the connecting role. This is the bootstrap for
  a developer's own Postgres, which has no roles. `FORCE` keeps those objects bound to the policy
  whoever owns them.
- `deploy/roles.sql` is applied before the first migration. `ALTER DEFAULT PRIVILEGES` binds
  only the objects created after it.
- Role names derive from `DB_SCHEMA`, through `owner_role` and `app_role`. Two projects that
  hard-code `app_owner` collide on a shared cluster, and the second to migrate inherits the
  first's grants.

## Considered options

- **Migrate on startup, with an owner connection.** This puts the credential that can drop the
  schema into the process most exposed to the internet. The configuration that ships to
  production then differs from the one developers run every day. pg-boss, Graphile Worker and
  River all keep migration out of the runtime role for the same reason.
- **Grant the application role `CREATE`.** The split then protects nothing, and the split is the
  deliverable.
- **One function with a mode flag, `auto` or `check`.** Each process can reach only one value, so
  the flag is dead configuration that looks like a choice.
- **Read each entry's SQL for the tables it changes, and refuse a newer entry that changes a
  table this build creates.** 0.115.0 to 0.122.0 did this. It judged a whole table from the form
  of a statement, and refused entries that the older build reads and writes without harm. Each
  harmless pattern it learns makes the guess longer and leaves the next one refused.
- **Refuse every newer entry: an exact match.** Every deploy that adds an entry then has a window
  in which the previous build does not restart. A project that cannot take the window asserts
  compatibility by hand, and that assertion goes wrong where nothing checks it.
- **Declare each entry as one that adds or one that changes.** A declaration asserts by hand
  what an older build does, and nothing checks it.
- **Record a schema digest, and a list of digests that may serve.** The digest changes with
  inputs that do not change the schema, and each schema change must declare the digest before it.
- **Tolerate a bounded number of unknown entries.** The bound is a guess about how long a rollout
  takes. Nobody tunes it, and every deployment eventually exceeds it.
- **Compare the highest applied key, `max(key)`.** It cannot see an entry keyed below an existing
  one. Every author must then remember where to put a key, and a wrong key fails silently.
- **Check entry hashes at deploy, as Flyway and Liquibase do.** The edit is visible at commit
  time, so a deploy is the latest place to catch it, not the earliest. A deploy check also
  changes `applied_once`, the table the first migration creates. Alembic checks neither.
  [docs/schema.md](../../schema.md) says what that means for a project that moves to it.

## Consequences

- `make migrate` must be wired into the platform's release step. `docs/deployment.md` names the
  hook on each platform. The step is idempotent and holds an advisory lock, so a hook that fires
  more than once is safe.
- A skipped release step fails the deploy and corrupts nothing. The new version refuses to start
  and names the entries the database has not applied.
- A newer entry does not stop the previous build from starting, and a rollback of the
  application needs no rollback of the schema.
- A constraint is not a shape. A `CHECK`, a `NOT NULL`, a unique index or a foreign key that a
  newer entry adds, and that the writer's type does not state, can refuse a write of the older
  build. `make shapes-check` does not see it. The write fails and says why, and
  `devtools/upgrade-check.sh` finds it in the data it runs. State the rule in the writer's type,
  so the shape carries it.
- A policy or a trigger is not a shape either. A narrower policy makes the older build read fewer
  rows, and a trigger can change the rows it writes. Neither raises an error.
- A column that the older build names only in SQL, as in a `WHERE` or a `JOIN`, has no shape.
  `test_every_entry_is_additive` keeps it, and the test reads the forms that it names.
- An older build that writes a row without naming its columns, or reads one with `SELECT *`,
  meets a column it does not know.
- A new column lands twice: in its table's `CREATE`, and as a repair entry for a database that
  already has the table. The `CREATE`'s hash is then re-recorded by hand in
  `.schema-baseline.json`, in the same commit as the repair. `ddl.py` states the pattern.
- A cosmetic edit to a shipped entry also fails the gate. Nothing can tell a reformat from a new
  column, and the failure it prevents is silent.
- The hash check sees only a working tree. A build that did not pass the gate is not caught at
  deploy.
