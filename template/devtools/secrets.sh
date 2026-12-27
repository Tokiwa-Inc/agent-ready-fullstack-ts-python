#!/bin/sh
set -eu

case "${1:-}" in
    "" | fetch | tool) ;;
    *)
        echo "secrets: no such mode '$1'. Give no mode to scan, 'fetch' to fetch gitleaks, or 'tool' to print the path of the pinned gitleaks." >&2
        exit 1
        ;;
esac

version=8.30.1

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

case "$(uname -s)_$(uname -m)" in
    Darwin_arm64) platform=darwin_arm64 ;;
    Darwin_x86_64) platform=darwin_x64 ;;
    Linux_x86_64) platform=linux_x64 ;;
    Linux_aarch64) platform=linux_arm64 ;;
    *)
        echo "secrets: gitleaks publishes no build for $(uname -sm)" >&2
        exit 1
        ;;
esac

scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

tool="$root/build/tools/gitleaks-$version/gitleaks"
if [ "${1:-}" = fetch ]; then
    [ ! -x "$tool" ] || exit 0
    archive="gitleaks_${version}_${platform}.tar.gz"
    sum="$(awk -v name="$archive" '$2 == name { print $1 }' devtools/gitleaks.sums)"
    [ -n "$sum" ] || {
        echo "secrets: devtools/gitleaks.sums has no checksum for $archive" >&2
        exit 1
    }
    held="$(sh devtools/pinned.sh gitleaks/gitleaks "v$version" "$archive" "$sum")"
    tar -xzf "$held" -C "$scratch" gitleaks
    mkdir -p "$(dirname "$tool")"
    mv "$scratch/gitleaks" "$tool"
    exit 0
fi

[ -x "$tool" ] || {
    echo "secrets: $tool is not here, and a check fetches nothing. Run \`make install\`, or \`sh devtools/secrets.sh fetch\`." >&2
    exit 1
}
if [ "${1:-}" = tool ]; then
    echo "$tool"
    exit 0
fi

tree="$(sh devtools/worktree-tree.sh)"
git archive -o "$scratch/tree.tar" "$tree"
mkdir "$scratch/tree"
tar -xf "$scratch/tree.tar" -C "$scratch/tree"
cd "$scratch/tree"
"$tool" dir . --no-banner --redact --log-level warn --verbose --exit-code 1
