#!/bin/sh
set -eu

bundle=$1
if [ ! -f "$bundle/miniforge.sh" ]; then
    mkdir -p /opt/conda
    exit 0
fi

(cd "$bundle" && sha256sum --check --quiet SHA256SUMS)
bash "$bundle/miniforge.sh" -b -p /opt/conda
rm -rf /opt/conda/pkgs
