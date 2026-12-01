#!/bin/sh
set -eu

plan=$1
runtime=$2
tab=$(printf '\t')
export LC_ALL=C DEBIAN_FRONTEND=noninteractive

downloads=$(mktemp -d)
trap 'rm -rf "$downloads"' EXIT
chmod 0755 "$downloads"
# A cache mount keeps downloaded packages across builds; without one the
# archives live in the temporary directory and the build starts from scratch.
archives=${APT_ARCHIVES_DIR:-$downloads/archives}
source_parts="$downloads/sources.list.d"
mkdir -p "$archives" "$source_parts"
chmod 0755 "$archives"
cp -a /etc/apt/sources.list.d/. "$source_parts/"
if [ -f "$source_parts/kali.sources" ]; then
    # Use an explicit mirror during the build, retaining the suite and signature key.
    mirror=${APT_MIRROR:-http://kali.download/kali/}
    sed -i "s|http://http\.kali\.org/kali/|$mirror|" "$source_parts/kali.sources"
fi

apt() {
    apt-get -o "Dir::Cache::archives=$archives" -o "Dir::Etc::sourceparts=$source_parts" "$@"
}

apt -o APT::Update::Error-Mode=any update
set --

while IFS="$tab" read -r package arch version digest; do
    set -- "$@" "$package=$version"
done < "$plan"

while IFS= read -r package; do
    set -- "$@" "$package"
done < "$runtime"
apt --download-only install -y --no-install-recommends --no-remove --reinstall "$@"

while IFS="$tab" read -r package arch version digest; do
    (
        # A shared cache may hold several versions of one package, so select the
        # exact locked version instead of assuming a single match.
        found=
        for candidate in "$archives/${package}_"*.deb; do
            [ -f "$candidate" ] || continue
            if [ "$(dpkg-deb -f "$candidate" Package 2>/dev/null)" = "$package" ] &&
               [ "$(dpkg-deb -f "$candidate" Architecture 2>/dev/null)" = "$arch" ] &&
               [ "$(dpkg-deb -f "$candidate" Version 2>/dev/null)" = "$version" ]; then
                found=$candidate
                break
            fi
        done
        if [ -z "$found" ]; then
            printf '%s: expected a cached direct tool package\n' "$package" >&2
            exit 1
        fi
        printf '%s  %s\n' "$digest" "$found" | sha256sum --check
    )
done < "$plan"

apt --no-download install -y --no-install-recommends --no-remove --reinstall "$@"

while IFS="$tab" read -r package arch version digest; do
    actual=$(dpkg-query -W -f='${Architecture}\t${Version}\t${db:Status-Status}' "$package:$arch")
    expected=$(printf '%s\t%s\tinstalled' "$arch" "$version")
    if [ "$actual" != "$expected" ]; then
        printf 'Package %s differs from the approved lock: %s\n' "$package" "$actual" >&2
        exit 1
    fi
done < "$plan"

rm -rf /var/lib/apt/lists/*
