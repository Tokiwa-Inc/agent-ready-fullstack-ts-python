#!/bin/bash
set -euo pipefail

usage="usage: with-container.sh TARGET PREFIX SECONDS PROBE DOCKER-RUN-ARGUMENTS... IMAGE [IMAGE-ARGUMENTS...] -- COMMAND..."
[ "$#" -ge 6 ] || { echo "$usage" >&2; exit 2; }
target=$1
prefix=$2
within=$3
probe=$4
shift 4
case "$prefix" in
    '' | [!A-Z]* | *[!A-Z0-9_]*) echo "with-container: PREFIX is upper case letters, digits and underscores, and '$prefix' is not" >&2; exit 2 ;;
esac
case "$within" in
    '' | *[!0-9]*) echo "with-container: SECONDS is a whole number, and '$within' is not" >&2; exit 2 ;;
esac
run=()
while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    run+=("$1")
    shift
done
[ "${#run[@]}" -ge 1 ] && [ "$#" -ge 2 ] || { echo "$usage" >&2; exit 2; }
shift

if ! refusal=$(docker info 2>&1 >/dev/null); then
    echo "$target needs Docker, and \`docker info\` fails: $(printf '%s\n' "$refusal" | sed -n '/./{p;q;}')" >&2
    exit 1
fi

name=$target-$$
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker run -d --name "$name" "${run[@]}" >/dev/null

export "${prefix}_CONTAINER=$name"
ports=$(docker port "$name")
if [ -n "$ports" ]; then
    while read -r published _ address; do
        variable=${prefix}_ADDR_${published%/*}
        [ -n "${!variable:-}" ] || export "$variable=$address"
    done <<<"$ports"
fi

not_ready() {
    echo >&2
    echo "$target: the container $name $1. Its last log lines:" >&2
    docker logs --tail 20 "$name" >&2
    exit 1
}

deadline=$((SECONDS + within))
printf '%s: %s, ready within %ss' "$target" "$name" "$within"
until sh -c "$probe" >/dev/null 2>&1; do
    running=$(docker ps -q --filter "name=^$name\$" --filter status=running)
    [ -n "$running" ] || not_ready "exited before it was ready"
    [ "$SECONDS" -lt "$deadline" ] || not_ready "was not ready within ${within}s"
    printf '.'
    sleep 0.5
done
echo ' ready'
"$@"
