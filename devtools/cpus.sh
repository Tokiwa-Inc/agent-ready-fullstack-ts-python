#!/bin/sh
set -eu

own_cgroup="${1:-/proc/self/cgroup}"
cgroups="${2:-/sys/fs/cgroup}"

if [ "$(uname -s)" = Darwin ]; then
    cpus="$(sysctl -n hw.logicalcpu)"
else
    cpus="$(nproc)"
fi

if [ -e "$own_cgroup" ]; then
    own="$(sed -n 's/^0::\(.*\)$/\1/p' "$own_cgroup")"
    case "$own" in
    '' | /*) ;;
    *)
        echo "cpus.sh: the cgroup '$own' in $own_cgroup is not an absolute path" >&2
        exit 1
        ;;
    esac
    dir="$cgroups${own%/}"
    while :; do
        if [ -r "$dir/cpu.max" ]; then
            read -r quota period <"$dir/cpu.max"
            if [ "$quota" != max ]; then
                allowed=$(( (quota + period - 1) / period ))
                [ "$allowed" -ge "$cpus" ] || cpus="$allowed"
            fi
        fi
        [ "$dir" != "$cgroups" ] || break
        dir="${dir%/*}"
    done
fi

echo "$cpus"
