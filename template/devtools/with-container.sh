#!/bin/bash
set -euo pipefail

usage="usage: with-container.sh TARGET PREFIX SECONDS PROBE DOCKER-RUN-ARGUMENTS... IMAGE [IMAGE-ARGUMENTS...] -- COMMAND..."
[ "$#" -ge 6 ] || { echo "$usage" >&2; exit 2; }
target=$1
prefix=$2
seconds=$3
probe=$4
shift 4
case "$prefix" in
    '' | [!A-Z]* | *[!A-Z0-9_]*) echo "with-container: PREFIX is upper case letters, digits and underscores, and '$prefix' is not" >&2; exit 2 ;;
esac
case "$seconds" in
    '' | *[!0-9]*) echo "with-container: SECONDS is a whole number, and '$seconds' is not" >&2; exit 2 ;;
esac
docker_args=()
while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    docker_args+=("$1")
    shift
done
[ "${#docker_args[@]}" -ge 1 ] && [ "$#" -ge 2 ] || { echo "$usage" >&2; exit 2; }
shift

if ! refusal=$(docker info 2>&1 >/dev/null); then
    echo "$target needs Docker, and \`docker info\` fails: $(printf '%s\n' "$refusal" | sed -n '/./{p;q;}')" >&2
    exit 1
fi

name=$target-$$
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker run --pull never -d --name "$name" "${docker_args[@]}" >/dev/null || {
    echo "$target: a check pulls no image. If Docker says above that it has no such image, run \`make db-images\`, or \`docker pull\` that image." >&2
    exit 1
}

export "${prefix}_CONTAINER=$name"
ports=$(docker port "$name")
exported=" "
if [ -n "$ports" ]; then
    while read -r published _ address; do
        port=${published%/*}
        case "$exported" in *" $port "*) continue ;; esac
        export "${prefix}_ADDR_$port=$address"
        exported="$exported$port "
    done <<<"$ports"
fi

not_ready() {
    echo >&2
    echo "$target: the container $name $1. Its last log lines:" >&2
    docker logs --tail 20 "$name" >&2
    exit 1
}

deadline=$((SECONDS + seconds))
printf '%s: %s, ready within %ss' "$target" "$name" "$seconds"
until perl -e 'alarm shift; exec @ARGV' "$((deadline > SECONDS ? deadline - SECONDS : 1))" sh -c "$probe" >/dev/null 2>&1; do
    running=$(docker ps -q --filter "name=^$name\$" --filter status=running)
    [ -n "$running" ] || not_ready "exited before it was ready"
    [ "$SECONDS" -lt "$deadline" ] || not_ready "was not ready within ${seconds}s"
    printf '.'
    sleep 0.5
done
echo ' ready'
"$@"
