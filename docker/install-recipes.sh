#!/bin/sh
set -eu

bundle=$1
tools=$2
links=$3
tab=$(printf '\t')
mkdir -p "$tools" "$links"

while IFS="$tab" read -r id source install_mode entrypoint; do
    input="$bundle/$id"
    prefix="$tools/$id"
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    printf 'Installing %s (%s)\n' "$id" "$source" >&2
    mkdir -p "$prefix/bin" "$work/source"
    if [ "$source" = git ]; then
        tar -xf "$input/source.tar" -C "$work/source"
    fi
    if [ "$install_mode" = recipe ]; then
        (
            cd "$work"
            TOOL_ID="$id" SOURCE_DIR="$work/source" ARTIFACT_PATH="$input/artifact" \
                INSTALL_PREFIX="$prefix" TARGET_PLATFORM=linux/amd64 \
                /bin/sh "$input/install.sh"
        )
    else
        install -m 0755 "$input/artifact" "$prefix/bin/$entrypoint"
    fi
    program="$prefix/bin/$entrypoint"
    if [ ! -f "$program" ] || [ ! -x "$program" ]; then
        printf '%s: missing executable %s\n' "$id" "$program" >&2
        exit 1
    fi
    case "$(realpath "$program")" in
        "$prefix"/*) ;;
        *) printf '%s: executable escapes its install prefix\n' "$id" >&2; exit 1 ;;
    esac
    if command -v -- "$entrypoint" >/dev/null || [ -e "$links/$entrypoint" ] || [ -L "$links/$entrypoint" ]; then
        printf '%s: entrypoint %s already exists\n' "$id" "$entrypoint" >&2
        exit 1
    fi
    ln -s "$program" "$links/$entrypoint"
    rm -rf "$work"
    trap - EXIT
done < "$bundle/plan.tsv"
