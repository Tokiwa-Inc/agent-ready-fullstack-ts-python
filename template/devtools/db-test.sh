#!/bin/bash
set -euo pipefail

[ "$#" -ge 2 ] || { echo "usage: db-test.sh IMAGE PYTEST-ARGUMENTS..." >&2; exit 2; }
image=$1
shift

server_settings=(
    -c fsync=off
    -c synchronous_commit=off
    -c full_page_writes=off
    -c jit=off
    -c autovacuum=off
    -c max_wal_size=2GB
    -c checkpoint_timeout=1h
)

with_docker() {
    exec devtools/with-container.sh db-test DB 600 'docker exec "$DB_CONTAINER" pg_isready -h 127.0.0.1 -q' \
        -p 127.0.0.1::5432 -e POSTGRES_PASSWORD=test -e POSTGRES_INITDB_ARGS=--no-sync \
        "$image" "${server_settings[@]}" -- \
        sh -c 'cd backend && PGPASSWORD=test TEST_DATABASE_URL="postgres://postgres@$DB_ADDR_5432/postgres" exec uv run --no-sync pytest "$@"' \
        sh "$@"
}

server_bin() {
    if command -v initdb >/dev/null 2>&1 && command -v pg_ctl >/dev/null 2>&1; then
        dirname "$(command -v initdb)"
    elif command -v pg_config >/dev/null 2>&1 && [ -x "$(pg_config --bindir)/initdb" ]; then
        pg_config --bindir
    else
        echo "db-test: Docker does not answer, and initdb and pg_ctl are not on PATH or in pg_config --bindir. Start Docker, install the Postgres server, or set TEST_DATABASE_URL." >&2
        exit 1
    fi
}

with_local_server() {
    bin=$(server_bin)
    dir=$(mktemp -d /tmp/db-test.XXXXXX)
    trap '"$bin/pg_ctl" -D "$dir/data" -m immediate -w stop >/dev/null 2>&1 || true; rm -rf "$dir"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    "$bin/initdb" -D "$dir/data" -U postgres --auth=trust -E UTF8 --locale=C --no-sync >"$dir/initdb.log" 2>&1 \
        || { cat "$dir/initdb.log" >&2; exit 1; }
    "$bin/pg_ctl" -D "$dir/data" -l "$dir/server.log" -w \
        -o "-c listen_addresses='' -c unix_socket_directories='$dir' ${server_settings[*]}" start >/dev/null \
        || { cat "$dir/server.log" >&2; exit 1; }
    echo "$("$bin/postgres" --version) on socket $dir ready"
    cd backend
    TEST_DATABASE_URL="postgresql://postgres@/postgres?host=$dir" uv run --no-sync pytest "$@"
}

if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    with_docker "$@"
else
    with_local_server "$@"
fi
