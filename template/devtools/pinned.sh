#!/bin/sh
set -eu

[ "$#" -eq 4 ] || { echo "usage: pinned.sh OWNER/REPOSITORY TAG ASSET SHA256" >&2; exit 2; }
repository=$1
tag=$2
asset=$3
pin=$4

cache="${XDG_CACHE_HOME:-$HOME/.cache}/pinned"
held="$cache/$pin-$asset"

digest() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1"
    else
        shasum -a 256 "$1"
    fi | cut -d' ' -f1
}

verified() {
    got="$(digest "$1")"
    [ "$got" = "$pin" ] || {
        echo "pinned: $1 hashed $got, and the pin of $asset says $pin. Remove the file if it is the cached copy." >&2
        exit 1
    }
}

if [ ! -f "$held" ]; then
    mkdir -p "$cache"
    part="$(mktemp "$cache/part.XXXXXX")"
    trap 'rm -f "$part"' EXIT
    curl -fsSL --connect-timeout 10 --max-time 60 -o "$part" "https://github.com/$repository/releases/download/$tag/$asset"
    verified "$part"
    mv "$part" "$held"
fi
verified "$held"
echo "$held"
