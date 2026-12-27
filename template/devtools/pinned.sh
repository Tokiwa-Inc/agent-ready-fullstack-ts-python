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

download() {
    curl -fsSL -o "$1" "https://github.com/$repository/releases/download/$tag/$asset" && return 0
    echo "pinned: the release link of $asset failed. Fetching it through the GitHub API." >&2
    address="$(curl -fsSL "https://api.github.com/repos/$repository/releases/tags/$tag" | awk -v name="\"$asset\"," '
        $1 == "\"url\":" && $2 ~ /\/releases\/assets\// { url = $2 }
        $1 == "\"name\":" && $2 == name { gsub(/[",]/, "", url); print url; exit }')"
    [ -n "$address" ] || {
        echo "pinned: the GitHub API names no asset $asset in the release $tag of $repository" >&2
        return 1
    }
    curl -fsSL -H "Accept: application/octet-stream" -o "$1" "$address"
}

if [ ! -f "$held" ]; then
    mkdir -p "$cache"
    part="$(mktemp "$cache/part.XXXXXX")"
    trap 'rm -f "$part"' EXIT
    download "$part"
    verified "$part"
    mv "$part" "$held"
fi
verified "$held"
echo "$held"
