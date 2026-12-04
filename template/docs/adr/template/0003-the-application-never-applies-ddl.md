# 0003. The application never applies DDL, and it refuses a schema that changes a table it creates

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

An older build does not read a table that it does not create. So an entry that only adds a table,
a nullable column or an index does not affect it. An entry that changes a table the older build
creates can refuse its writes, or change the rows it reads, and the write still reports success.
The difference is in the entry itself, so a reader of the SQL can decide it, and a person does not.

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
- **A newer entry passes when it changes no table this build creates.** `changed_tables` in
  `app/store/changes.py` reads each entry and gives the tables it changes. A statement that only
  adds changes no table: a new table, an index on plain columns that is not unique, and a column
  of a built-in type with no constraint. Any other statement changes the table it names, and a
  foreign key also changes the table it references. An entry that `changed_tables` cannot read
  may change every table. The decision comes from the SQL, so nobody asserts compatibility by
  hand.
- The ledger records what each entry changes, beside its key, in `changes`. An older build
  does not carry the newer entries, so it reads what they change from there. `apply` records it on
  every run, and keeps the strictest reading of each key, so an older release step does not undo
  the reading of a newer one. A row written before the column existed holds `NULL`. Only a build
  that carries its key reads the column, so nothing reads that row.
- `check` and `apply` raise `SchemaTooNewError` on a newer entry that changes a table this build
  creates, or that may change every table. The message names each entry and what it changes.
  `check` returns `Checked`, whose `newer` names each newer key that it accepted, and the
  `serving` log line reports them.
- A table that a changed statement names must be one that the entries create. A table created
  some other way can be one that an older build reads, so the statement then may change every
  table.
- `DECLARED_CHANGES` in `app/store/ddl.py` gives the tables for an entry that `changed_tables`
  cannot read, such as an entry that a project's own generator writes. `entry_changes` refuses a
  declaration for an entry that `changed_tables` reads, so the SQL decides wherever it can.
- `apply` reads the newer entries under the migration lock. Where the ledger holds a newer entry,
  `apply` leaves the writes withheld from the application role as the newer release step left
  them. An older build withholds fewer writes than a newer one.
- The comparison is the set of applied keys. `_apply_all` runs every entry on every call, under
  an advisory lock, and relies on each entry being idempotent. A key decides the order in which an
  entry runs, never whether it runs.
- `known_version` and `schema_version` report the highest key, for `make migrate` to print. No
  decision reads them.
- Migrations are additive. `tests/store/test_schema.py::test_every_entry_is_additive` refuses
  `DROP TABLE`, `DROP COLUMN`, `ALTER COLUMN ... TYPE` and `RENAME`. They prevent a
  half-finished deploy from leaving a schema that no build can read.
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
- **Warn when the database is ahead, and serve.** This prevents a crash loop during a rolling
  deploy. But it serves an entry that changes a table this build writes, and nothing says so.
- **Refuse every newer entry: an exact match.** Every deploy that adds an entry then has a window
  in which the previous build does not restart. A project that cannot take the window asserts
  compatibility by hand, and that assertion goes wrong where nothing checks it.
- **Declare each entry as one that adds or one that changes, and lint the declaration.** The
  lint decides the same question from the same SQL, so the declaration is a second source of
  truth. A declaration stays only for an entry that `changed_tables` cannot read.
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
- An entry that changes a table opens a window in a rolling deploy. After the release step, the
  database is ahead of every instance of the previous version. `GET /ready` calls `check`, so a
  platform that probes it takes those instances out of rotation. An instance of the previous
  version that restarts refuses to start. The window lasts until the rollout replaces the last
  old instance. Ship such an entry as a release of its own, or make the migration and the rollout
  one step: scale down, migrate, scale up.
- An entry that only adds opens no window, and a rollback of the application needs no rollback of
  the schema. After an entry that changes a table, the previous version refuses to start. Roll
  the schema back, or roll forward to a fixed build.
- `changed_tables` sees the schema and not the code. An older build that writes a row without naming
  its columns, or reads one with `SELECT *`, meets a column it does not know. A value that a newer
  build writes into a column that an older build reads is a shape:
  [0035](0035-every-place-that-one-build-writes-and-another-reads-has-a-location-and-a-shape.md).
- An index on a column that an older build writes can refuse a value too large for the index.
  `changed_tables` reads a new index that is not unique as one that changes no table.
- A new column lands twice: in its table's `CREATE`, and as a repair entry for a database that
  already has the table. The `CREATE`'s hash is then re-recorded by hand in
  `.schema-baseline.json`, in the same commit as the repair. `ddl.py` states the pattern.
- A cosmetic edit to a shipped entry also fails the gate. Nothing can tell a reformat from a new
  column, and the failure it prevents is silent.
- The hash check sees only a working tree. A build that did not pass the gate is not caught at
  deploy.
