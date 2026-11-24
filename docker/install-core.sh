#!/bin/sh
set -eu

plan=$1
runtime=$2
tab=$(printf '\t')
export LC_ALL=C DEBIAN_FRONTEND=noninteractive

downloads=$(mktemp -d)
trap 'rm -rf "$downloads"' EXIT
chmod 0755 "$downloads"
archives="$downloads/archives"
source_parts="$downloads/sources.list.d"
mkdir "$archives" "$source_parts"
cp -a /etc/apt/sources.list.d/. "$source_parts/"
if [ -f "$source_parts/kali.sources" ]; then
    # Use Kali's direct endpoint during the build, retaining the suite and signature key.
    sed -i 's|http://http\.kali\.org/kali/|http://kali.download/kali/|' "$source_parts/kali.sources"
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
        set -- "$archives/${package}_"*.deb
        if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
            printf '%s: expected one cached direct tool package\n' "$package" >&2
            exit 1
        fi
        printf '%s  %s\n' "$digest" "$1" | sha256sum --check
        [ "$(dpkg-deb -f "$1" Package)" = "$package" ]
        [ "$(dpkg-deb -f "$1" Architecture)" = "$arch" ]
        [ "$(dpkg-deb -f "$1" Version)" = "$version" ]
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
