#!/bin/bash
set -euo pipefail

[ "$#" -ge 3 ] || { echo "usage: pool-test.sh PG_IMAGE PGBOUNCER_IMAGE PYTEST-ARGUMENTS..." >&2; exit 2; }
pg_image=$1
pgbouncer_image=$2
shift 2

if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
    echo "pool-test: Docker does not answer. Start Docker, or set TEST_DATABASE_URL and TEST_PGBOUNCER_URL." >&2
    exit 1
fi

server_settings=(
    -c fsync=off
    -c synchronous_commit=off
    -c full_page_writes=off
    -c jit=off
    -c autovacuum=off
    -c max_wal_size=2GB
    -c checkpoint_timeout=1h
)

net="pool-test-$$-net"
pg_name="pool-test-$$-pg"
pgb_name="pool-test-$$-pgb"

cleanup() {
    docker rm -f "$pgb_name" "$pg_name" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

wait_ready() {
    local name=$1
    local attempts=$2
    local label=$3
    shift 3
    local running
    for _ in $(seq 1 "$attempts"); do
        if "$@" >/dev/null 2>&1; then
            return 0
        fi
        running=$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || printf 'false')
        if [ "$running" != "true" ]; then
            echo "pool-test: $label ($name) exited before becoming ready" >&2
            docker logs --tail 20 "$name" >&2 || true
            return 1
        fi
        sleep 1
    done
    echo "pool-test: $label ($name) did not become ready in time" >&2
    docker logs --tail 20 "$name" >&2 || true
    return 1
}

docker network create "$net" >/dev/null

start() {
    docker run --pull never -d "$@" >/dev/null || {
        echo "pool-test: a check pulls no image. If Docker says above that it has no such image, run \`make db-images\`." >&2
        exit 1
    }
}

start \
    --name "$pg_name" \
    --network "$net" \
    --network-alias postgres \
    -p 127.0.0.1::5432 \
    -e POSTGRES_PASSWORD=test \
    -e POSTGRES_INITDB_ARGS=--no-sync \
    "$pg_image" "${server_settings[@]}"

wait_ready "$pg_name" 60 postgres docker exec "$pg_name" pg_isready -h 127.0.0.1 -q

start \
    --name "$pgb_name" \
    --network "$net" \
    --network-alias pgbouncer \
    -p 127.0.0.1::6432 \
    -e DB_HOST=postgres \
    -e DB_PORT=5432 \
    -e DB_USER=postgres \
    -e DB_PASSWORD=test \
    -e AUTH_TYPE=scram-sha-256 \
    -e 'AUTH_QUERY=SELECT usename, passwd FROM pg_shadow WHERE usename=$1' \
    -e POOL_MODE=transaction \
    -e DEFAULT_POOL_SIZE=4 \
    -e MAX_CLIENT_CONN=100 \
    -e SERVER_ROUND_ROBIN=1 \
    -e MAX_PREPARED_STATEMENTS=0 \
    -e IGNORE_STARTUP_PARAMETERS=extra_float_digits \
    -e LISTEN_PORT=6432 \
    -e ADMIN_USERS=postgres \
    "$pgbouncer_image"

wait_ready "$pgb_name" 30 pgbouncer docker exec "$pg_name" pg_isready -h pgbouncer -p 6432 -q

pg_addr=$(docker port "$pg_name" 5432/tcp | sed -n '1s/^0\.0\.0\.0:/127.0.0.1:/; 1p')
pgb_addr=$(docker port "$pgb_name" 6432/tcp | sed -n '1s/^0\.0\.0\.0:/127.0.0.1:/; 1p')
[ -n "$pg_addr" ] && [ -n "$pgb_addr" ] || { echo "pool-test: failed to resolve mapped ports" >&2; exit 1; }

echo "pool-test: postgres=$pg_addr pgbouncer=$pgb_addr ready"
(
    cd backend
    PGPASSWORD=test \
    TEST_DATABASE_URL="postgres://postgres@$pg_addr/postgres" \
    TEST_PGBOUNCER_URL="postgres://postgres@$pgb_addr/postgres" \
    exec uv run --no-sync pytest "$@"
)
