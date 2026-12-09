# 0039. Transaction pooling keeps sessions unpinned

Date: 2026-12-07

## Status

Accepted.

## Context

An external transaction pooler — PgBouncer in transaction mode, AWS RDS Proxy, or Cloud SQL
Managed Pooling — assigns one server session to one transaction at a time. Between transactions,
another client or another tenant uses the same server session.

These patterns in direct-connection code break transaction pooling:

- **Parameterized `set_config` calls.** `SELECT set_config($1, $2, true)` executes a protocol
  function call. AWS RDS Proxy pins a client session to one server connection when it sees
  pinning call patterns, which stops multiplexing.
- **Session-mutating helpers.** `PostgresDatabase.connection()` ran `SET_ACTING` (`set_config`
  with `is_local = false`) and relied on asyncpg's `RESET ALL` on release. RDS Proxy pins or
  rejects session `SET` and `RESET ALL`. Session state left behind without reset leaks across
  tenants or actors.
- **Startup parameters and prepared statements.** PgBouncer rejects unlisted `server_settings` in
  the startup packet as unsupported startup parameters, and managed proxies pin sessions that
  carry them. Protocol prepared statements (`statement_cache_size > 0`) belong to one Postgres
  backend and fail with `InvalidSQLStatementNameError` when the next transaction routes to
  another backend.
- **Non-transactional checks and pooled `LISTEN`.** Reading server limits or running `check()`
  outside an explicit transaction skips transaction-local settings. Opening `LISTEN` through a
  transaction pooler receives no `NOTIFY` across transactions or pins a backend session.

## Decision

- **`SET LOCAL` with literal quoting behind a transaction pooler.** `local_search_path_sql`,
  `local_setting_sql`, and `quote_literal` in `app/store/conn.py` validate GUC names with
  `InvalidSettingName`, reject NUL bytes, and double single quotes. `local_tenant_and_acting_sql` in
  `app/store/acting.py` builds one `; `-joined `SET LOCAL` script with optional `prefix` statements,
  `TENANT_GUC` (`app.tenant_id`), and `ACTING_GUCS`. `PostgresDatabase` executes that script with no
  `$n` parameters, so asyncpg sends one Simple Query round trip per transaction and PgBouncer, Cloud
  SQL Managed Pooling, and AWS RDS Proxy stay unpinned.
- **No session mutators in `PostgresDatabase`.** This decision removes
  `PostgresDatabase.connection()` and `SET_ACTING`. `PostgresDatabase.unscoped(readonly=...)`
  opens an explicit transaction without a tenant scope for `check()`, `schema_version()`, and
  `JobClaims` (`claim`, `renew`, `returned`, `next_claim_within`).
- **Role default `search_path`.** `app/store/roles.py` and `deploy/roles.sql` set
  `ALTER ROLE <schema>_app SET search_path = "<schema>";` alongside statement and
  idle-in-transaction timeouts, so direct and pooled backend sessions start on the project's
  schema without startup `server_settings`.
- **On-demand pool sizing and idle eviction.** `PostgresDatabase` defaults `min_size` to `0` and
  `idle_lifetime` (`max_inactive_connection_lifetime`) to `60.0` seconds so idle processes release
  pooler slots quickly.
- **Explicit topology mode (`DATABASE_POOLING=direct|transaction`).**
  - `direct` (the default) sends startup `server_settings`, keeps prepared statements enabled, sets
    the tenant and who acts in one `set_config` statement and sends nothing as a connection goes
    back ([0040](0040-a-pooled-connection-carries-no-session-state.md)), and budgets connections
    from Postgres `max_connections` via
    `server_limits()` ([0022](0022-the-connections-of-every-process-fit-inside-max-connections.md)).
    When `DATABASE_POOL_SIZE` is set in `direct` mode, it fixes `Draws.pool` within the process's
    share of `max_connections`.
  - `transaction` omits startup `server_settings`, sets `statement_cache_size=0`, prepends
    `SET LOCAL` statements for `search_path`, `statement_timeout`, and
    `idle_in_transaction_session_timeout` to each transaction, skips querying `server_limits()`,
    and sizes the client pool via `pooled_budget(draws)` using `DATABASE_POOL_SIZE` (default `10`).
    Deployments in `transaction` mode may omit `DATABASE_INSTANCES`.
- **Separate direct connection for `LISTEN`/`NOTIFY`.** `JobClaims.listen` opens
  `PostgresDatabase.listen_connection()`. In `transaction` mode without a distinct direct
  `listen_dsn` (`DATABASE_LISTEN_URL`), `wiring.build_listen_dsn` refuses listening entrypoints at
  boot (`PoolingMisconfigured`), and `listen_connection()` raises `ListenRequiresDirectConnection`.
- **Generic credential callbacks.** `PostgresDatabase`, `Pool`, and `app/migrate.py::connect`
  accept `password` (and `listen_password` on `PostgresDatabase` and `Pool`). When `listen_dsn`
  is set, `listen_connection()` calls `listen_password` and never falls back to `password`. Cloud
  deployments can sign short-lived IAM tokens per destination host without adding cloud SDKs to
  the template.
- **PgBouncer transaction-mode conformance tier (`make pool-test`).** `devtools/pool-test.sh` runs
  `tests/pooling/` against Postgres behind PgBouncer (`pool_mode=transaction`,
  `max_prepared_statements=0`), verifying negative controls (`InvalidSQLStatementNameError` and
  rejected startup parameters), multiplexed tenant isolation, `unscoped()` bounds, direct `LISTEN`,
  separate `password` and `listen_password` callbacks, and the FastAPI app.

## Considered options

- **Keep `SELECT set_config($1, $2, true)` with `statement_cache_size=0`.** Works on PgBouncer,
  but pins sessions on AWS RDS Proxy. Rejected so one implementation serves every pooler cleanly.
- **Ship AWS RDS Proxy or Cloud SQL IAM token signers in `template/`.** Pulls cloud vendor SDKs
  (`boto3`, Google Auth) into a cloud-agnostic template and adds vendor code that many projects
  never deploy. Generic `password` and `listen_password` callables give each project an exact
  extension seam without cloud dependencies.
- **Keep `PostgresDatabase.connection()` in `direct` mode only.** Splitting the public database API
  by deployment topology lets store code pass `make db-test` in development and break under
  `DATABASE_POOLING=transaction`. Removing session mutation guarantees that every store and test
  runs identically in both modes.

## Consequences

- Existing deployments continue to run in `direct` mode by default and enable transaction pooling
  through environment variables (`DATABASE_POOLING=transaction`, `DATABASE_POOL_SIZE`, and
  `DATABASE_LISTEN_URL` on workers).
- Custom transaction blocks use `lent()` with `async with conn.transaction()` (or `unscoped()`,
  `reading()`, `scoped()`), because session-level `SET` statements do not survive across
  transactions.
- Deployments on cloud proxies bind short-lived IAM token generators to `password`,
  `listen_password`, and `app/migrate.py::connect(..., password=...)` per destination DSN.
