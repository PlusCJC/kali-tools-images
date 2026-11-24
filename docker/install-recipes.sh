#!/bin/sh
set -eu

bundle=$1
tools=$2
links=$3
environments=$4
tab=$(printf '\t')
mkdir -p "$tools" "$links" "$environments"

write_conda_launcher() {
    environment=$1
    shift
    {
        printf '#!/bin/sh\nunset PYTHONHOME PYTHONPATH\nexport PYTHONNOUSERSITE=1\n'
        printf 'exec /opt/conda/bin/conda run --no-capture-output -p "%s"' "$environment"
        printf ' "%s"' "$@"
        printf ' "$@"\n'
    } > "$links/$entrypoint"
    chmod 0755 "$links/$entrypoint"
}

while IFS="$tab" read -r id source install_mode entrypoint python conda_command; do
    input="$bundle/$id"
    prefix="$tools/$id"
    printf 'Installing %s (%s)\n' "$id" "$source" >&2
    if command -v -- "$entrypoint" >/dev/null || [ -e "$links/$entrypoint" ] || [ -L "$links/$entrypoint" ]; then
        printf '%s: entrypoint %s already exists\n' "$id" "$entrypoint" >&2
        exit 1
    fi
    venv=
    if [ "$python" != - ]; then
        venv="$environments/$id"
        "/usr/bin/python$python" -I -m venv --without-pip "$venv"
        actual=$("$venv/bin/python" -I -c 'import sys; print("%d.%d" % sys.version_info[:2])')
        case "$actual" in
            "$python"|"$python".*) ;;
            *) printf '%s: expected Python %s, found %s\n' "$id" "$python" "$actual" >&2; exit 1 ;;
        esac
    fi
    conda=
    if [ -n "$conda_command" ]; then
        conda="$environments/$id"
        test -x "$conda/bin/$conda_command"
    fi
    if [ "$source" = conda ]; then
        write_conda_launcher "$conda" "$conda/bin/$conda_command"
        continue
    fi
    if [ "$source" = apt ]; then
        printf '#!/bin/sh\nexec "%s/bin/python" -E -s "$@"\n' "$venv" > "$links/$entrypoint"
        chmod 0755 "$links/$entrypoint"
        continue
    fi

    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    mkdir -p "$prefix/bin" "$work/source"
    if [ "$source" = git ]; then
        tar -xf "$input/source.tar" -C "$work/source"
    fi
    if [ "$install_mode" = recipe ]; then
        (
            cd "$work"
            TOOL_ID="$id" SOURCE_DIR="$work/source" ARTIFACT_PATH="$input/artifact" \
                INSTALL_PREFIX="$prefix" TARGET_PLATFORM=linux/amd64 PYTHON_VENV="$venv" CONDA_ENV="$conda" \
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
    if [ -n "$conda" ]; then
        write_conda_launcher "$conda" "$conda/bin/python" -I "$program"
    elif [ -n "$venv" ]; then
        printf '#!/bin/sh\nexec "%s/bin/python" -E -s "%s" "$@"\n' "$venv" "$program" > "$links/$entrypoint"
        chmod 0755 "$links/$entrypoint"
    else
        ln -s "$program" "$links/$entrypoint"
    fi
    rm -rf "$work"
    trap - EXIT
done < "$bundle/plan.tsv"
