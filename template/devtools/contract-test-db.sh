#!/bin/bash
set -euo pipefail

: "${DB_CONTAINER:?make test-contract-db runs this through devtools/with-container.sh, which sets DB_CONTAINER}"
: "${DB_ADDR_5432:?make test-contract-db runs this through devtools/with-container.sh, which sets DB_ADDR_5432}"
docker exec -i "$DB_CONTAINER" psql -q -v ON_ERROR_STOP=1 -U postgres <deploy/roles.sql
docker exec "$DB_CONTAINER" psql -q -v ON_ERROR_STOP=1 -U postgres -c "ALTER ROLE app_app PASSWORD 'test'" >/dev/null
(cd backend && PGPASSWORD=test DATABASE_OWNER_URL="postgres://postgres@$DB_ADDR_5432/postgres" uv run --no-sync python -m app.migrate)
PGPASSWORD=test DATABASE_URL="postgres://app_app@$DB_ADDR_5432/postgres" exec sh devtools/contract-test.sh
