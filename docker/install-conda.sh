#!/bin/sh
set -eu

bundle=$1
environments=$2
if [ ! -f "$bundle/miniforge.sh" ]; then
    mkdir -p /opt/conda
    exit 0
fi

(cd "$bundle" && sha256sum --check --quiet SHA256SUMS)
bash "$bundle/miniforge.sh" -b -p /opt/conda
cache=$(mktemp -d)
trap 'rm -rf "$cache"' EXIT
export CONDA_PKGS_DIRS="$cache" CONDA_OFFLINE=true CONDA_NOTIFY_OUTDATED_CONDA=false
for spec in "$bundle"/*.explicit; do
    name=$(basename "$spec" .explicit)
    /opt/conda/bin/conda create --offline --yes --copy \
        --prefix "$environments/$name" --file "$spec"
done
rm -rf /opt/conda/pkgs
