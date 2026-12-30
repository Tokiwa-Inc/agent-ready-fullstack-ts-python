#!/usr/bin/env bash
set -euo pipefail

before=${1:?the previous application image by digest}
after=${2:?the candidate application image by digest}
fixture=${3:?the project upgrade fixture directory}
out=${4:?the proof file}
: "${UPGRADE_POSTGRES:?the pinned Postgres image}"
if [ -e "$out" ]; then echo "upgrade: the proof path already exists" >&2; exit 1; fi

for image in "$before" "$after"; do
  case "$image" in *@sha256:*) ;; *) echo "upgrade: each application image must name its digest" >&2; exit 1 ;; esac
done
fixture=$(cd "$fixture" && pwd)
name="upgrade-$$-$RANDOM"
started=$SECONDS
network=0
containers=""
temporary=""
cleanup() {
  for container in $containers; do docker rm -f "$container" > /dev/null; done
  if [ -n "$temporary" ]; then rm -f "$temporary"; fi
  if [ "$network" = 1 ]; then docker network rm "$name" > /dev/null; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker image inspect "$before" > /dev/null 2>&1 || docker pull "$before"
docker image inspect "$after" > /dev/null 2>&1 || docker pull "$after"
docker network create --internal "$name" > /dev/null
network=1
docker run --detach --rm --network "$name" --name "$name-db" \
  --env POSTGRES_PASSWORD=upgrade "$UPGRADE_POSTGRES" -c fsync=off -c jit=off > /dev/null
containers="$name-db"
ready_by=$((SECONDS + 600))
until docker exec "$name-db" pg_isready -U postgres -q; do
  if [ "$SECONDS" -ge "$ready_by" ]; then
    echo "upgrade: Postgres did not start within 600 seconds" >&2
    exit 1
  fi
  sleep 0.2
done

probe_of() {
  local which=$1 image=$2 status=0
  docker run --rm --entrypoint test "$image" -f /app/upgrade/probe.py || status=$?
  case "$status" in
    0) echo /app/upgrade/probe.py ;;
    1)
      echo "upgrade: the $which image carries no probe, so it runs the one in $fixture" >&2
      echo /upgrade/probe.py
      ;;
    *)
      echo "upgrade: the $which image could not be asked for its probe" >&2
      return 1
      ;;
  esac
}
before_probe=$(probe_of before "$before")
after_probe=$(probe_of after "$after")

start_reader() {
  local which=$1 image=$2
  docker run --detach --rm --network "$name" --read-only --tmpfs /tmp --name "$name-$which" \
    --mount "type=bind,src=$fixture,dst=/upgrade,readonly" \
    --env "UPGRADE_DATABASE_URL=postgresql://postgres@$name-db/postgres" --env PGPASSWORD=upgrade \
    --env PYSTOW_HOME=/tmp/pystow --env PYTHONDONTWRITEBYTECODE=1 --entrypoint python "$image" \
    -c 'import signal; signal.pause()' > /dev/null
  containers="$containers $name-$which"
}
start_reader before "$before"
start_reader after "$after"

phase() {
  local which=$1 began=$SECONDS probe
  shift
  case "$which" in before) probe=$before_probe ;; *) probe=$after_probe ;; esac
  docker exec "$name-$which" python \
    -c 'import os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_path(sys.argv.pop(1), run_name="__main__")' "$probe" "$@"
  echo "upgrade: $which $1 took $((SECONDS - began)) seconds" >&2
}

check_both() {
  local first second status=0
  phase before check &
  first=$!
  phase after check &
  second=$!
  wait "$first" || status=1
  wait "$second" || status=1
  test "$status" -eq 0
}

phase before seed
phase before check
phase after interrupt
phase before check
phase after migrate
check_both
phase after migrate
check_both
mkdir -p "$(dirname "$out")"
temporary=$(mktemp)
phase after proof "$before" "$after" "$((SECONDS - started))" > "$temporary"
mv "$temporary" "$out"
temporary=""
echo "upgrade: passed in $((SECONDS - started)) seconds"
