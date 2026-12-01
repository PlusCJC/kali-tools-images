#!/bin/sh
set -eu

bundle=$1
tools=$2
links=$3
environments=$4
tab=$(printf '\t')
mkdir -p "$tools" "$links" "$environments"

while IFS="$tab" read -r id source install_mode entrypoint python; do
    input="$bundle/$id"
    prefix="$tools/$id"
    printf 'Installing %s (%s)\n' "$id" "$source" >&2
    if command -v -- "$entrypoint" >/dev/null || [ -e "$links/$entrypoint" ] || [ -L "$links/$entrypoint" ]; then
        printf '%s: entrypoint %s already exists\n' "$id" "$entrypoint" >&2
        exit 1
    fi
    venv=
    spec=
    case "$python" in
        -) ;;
        conda:*)
            spec=${python#conda:}
            venv="$environments/$id"
            "${CONDA:-/opt/conda/bin/conda}" create -y -q -p "$venv" --no-default-packages "python=$spec"
            ;;
        venv:*)
            spec=${python#venv:}
            venv="$environments/$id"
            # Kept pip-free to save space; a recipe that needs pip runs
            # "$PYTHON" -m ensurepip first.
            "/usr/bin/python$spec" -I -m venv --without-pip "$venv"
            ;;
        *)
            # Older plans pass a bare version, which always means a venv.
            spec=$python
            venv="$environments/$id"
            "/usr/bin/python$spec" -I -m venv --without-pip "$venv"
            ;;
    esac
    if [ -n "$venv" ]; then
        actual=$("$venv/bin/python" -I -c 'import sys; print("%d.%d" % sys.version_info[:2])')
        case "$actual" in
            "$spec"|"$spec".*) ;;
            *) printf '%s: expected Python %s, found %s\n' "$id" "$spec" "$actual" >&2; exit 1 ;;
        esac
    fi
    interpreter=/usr/bin/python3
    if [ -n "$venv" ]; then
        interpreter="$venv/bin/python"
    fi
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    mkdir -p "$prefix/bin" "$work/source"
    if [ "$source" = git ]; then
        tar -xf "$input/source.tar" -C "$work/source"
    fi
    if [ "$install_mode" = recipe ]; then
        recipe_dir="$input/recipe"
        recipe="$recipe_dir/install.sh"
        if [ ! -f "$recipe" ]; then
            recipe_dir="$input"
            recipe="$input/install.sh"
        fi
        (
            cd "$work"
            TOOL_ID="$id" SOURCE_DIR="$work/source" ARTIFACT_PATH="$input/artifact" \
                INSTALL_PREFIX="$prefix" RECIPE_DIR="$recipe_dir" PYTHON="$interpreter" \
                ENTRYPOINT="$entrypoint" TARGET_PLATFORM=linux/amd64 PYTHON_VENV="$venv" \
                /bin/sh "$recipe"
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
    if [ -n "$venv" ]; then
        printf '#!/bin/sh\nexec "%s/bin/python" -E -s "%s" "$@"\n' "$venv" "$program" > "$links/$entrypoint"
        chmod 0755 "$links/$entrypoint"
    else
        ln -s "$program" "$links/$entrypoint"
    fi
    rm -rf "$work"
    trap - EXIT
done < "$bundle/plan.tsv"
