#!/bin/sh
set -eu

plan=$1
runtime=$2
tab=$(printf '\t')
export LC_ALL=C DEBIAN_FRONTEND=noninteractive

apt-get -o APT::Update::Error-Mode=any update
downloads=$(mktemp -d)
trap 'rm -rf "$downloads"' EXIT
chmod 0755 "$downloads"
set --

while IFS="$tab" read -r package arch version digest; do
    mkdir "$downloads/$package"
    chown _apt "$downloads/$package"
    (
        cd "$downloads/$package"
        apt-get download "$package:$arch=$version"
    )
    set -- "$@" "$downloads/$package/"*.deb
    for artifact in "$downloads/$package/"*.deb; do
        printf '%s  %s\n' "$digest" "$artifact" | sha256sum --check
        [ "$(dpkg-deb -f "$artifact" Package)" = "$package" ]
        [ "$(dpkg-deb -f "$artifact" Architecture)" = "$arch" ]
        [ "$(dpkg-deb -f "$artifact" Version)" = "$version" ]
    done
done < "$plan"

while IFS= read -r package; do
    set -- "$@" "$package"
done < "$runtime"
apt-get install -y --no-install-recommends --no-remove --reinstall "$@"

while IFS="$tab" read -r package arch version digest; do
    actual=$(dpkg-query -W -f='${Architecture}\t${Version}\t${db:Status-Status}' "$package:$arch")
    expected=$(printf '%s\t%s\tinstalled' "$arch" "$version")
    if [ "$actual" != "$expected" ]; then
        printf 'Package %s differs from the approved lock: %s\n' "$package" "$actual" >&2
        exit 1
    fi
done < "$plan"

rm -rf /var/lib/apt/lists/*
