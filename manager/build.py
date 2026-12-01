"""Resolve the penetration-testing tool lock and build the Core image."""

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid

import yaml

from . import sources
from .inventory import file_sha256, read_manifest
from .registry import PLATFORM, ROOT, SHA256, VERSION, input_digest, load_registry, matching


LOCK = ROOT / "locks/tools.lock.json"
ENVIRONMENT_LOCK = ROOT / "locks/environment.lock.json"
ARCH = PLATFORM.split("/")[1]
# A tool check must never hold the build open; interactive or network-bound
# commands are cut off and reported instead. Zero disables the limit.
DEFAULT_VERIFY_TIMEOUT = 180
# Mirrors the network policy of the recipe stage in the Dockerfile. Recipes may
# fetch their own dependencies, while the verification stage stays offline.
INSTALL_NETWORK = "enabled"
PYTHON_ENVS = ("auto", "venv", "conda")
# Dictionaries are optional: the default image ships without them.
WORDLIST_SETS = {"none": (), "basic": ("wordlists",), "full": ("seclists", "wordlists")}
MIRROR = r"https?://[A-Za-z0-9._~:/?#@!$()*+,;=%-]{4,300}"

APT_LOOKUP = r"""
export LC_ALL=C
apt-get -o APT::Update::Error-Mode=any update >&2
for spec do
    package=${spec%%=*}
    version=${spec#*=}
    if [ -z "$version" ]; then
        policy=$(apt-cache policy "$package")
        version=$(printf '%s\n' "$policy" | awk '$1 == "Candidate:" {print $2}')
        if [ -z "$version" ] || [ "$version" = "(none)" ]; then
            printf 'No APT candidate for %s\n' "$package" >&2
            exit 1
        fi
    fi
    printf '@package %s\n' "$package"
    if metadata=$(apt-cache show "$package=$version" 2>/dev/null) &&
       uri=$(apt-get -o Acquire::ForceHash=sha256 --print-uris download "$package=$version" 2>/dev/null); then
        printf '%s\n%s\n' "$metadata" "$uri"
    else
        printf '@missing\n'
    fi
done
"""

RUNTIME_CHECK = """
[ "$(id -un)" = kali ]
[ "$(id -u)" -eq 10001 ]
[ "$(id -g)" -eq 10001 ]
[ "$PWD" = /workspace ]
[ "$(command -v python3)" = /usr/bin/python3 ]
/usr/bin/python3 -I -c 'import json; assert json.loads("42") == 42'
probe=$(mktemp /workspace/.core-check.XXXXXX)
rm -- "$probe"
manifest=/opt/kali-pentest/inventory/tools.json
[ -r "$manifest" ] && [ ! -w "$manifest" ]
"""


def docker(*args, capture=False, check=True):
    command = ["docker", *args]
    result = subprocess.run(command, check=check, text=True, stdout=subprocess.PIPE if capture else None)
    return result.stdout


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def lock_digest(lock):
    return hashlib.sha256(json_text(lock).encode("utf-8")).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        file.write(json_text(value))
        temporary = Path(file.name)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_base(image):
    if "@" in image:
        return image
    manifest = json.loads(docker("buildx", "imagetools", "inspect", "--format", "{{json .Manifest}}", image, capture=True))
    if "manifests" in manifest:
        matches = [
            entry["digest"] for entry in manifest["manifests"]
            if entry.get("platform", {}).get("os") == "linux" and entry["platform"].get("architecture") == ARCH
        ]
        if len(matches) != 1:
            raise ValueError(f"{image}: expected exactly one manifest for {PLATFORM}")
        digest = matches[0]
    else:
        digest = manifest.get("digest")
    matching(digest, f"sha256:{SHA256}", f"{image} digest")
    return f"{image}@{digest}"


def apt_plan(tools, previous, refresh=False, only=frozenset()):
    """Split APT tools into entries reused from the approved lock and packages to resolve."""
    reused, pending = {}, {}
    for tool in tools:
        tool_id = tool["tool_id"]
        name = tool["package"]
        existing = previous.get(tool_id)
        if not isinstance(existing, dict) or existing.get("package") != name:
            existing = None
        desired = tool["version_ref"]
        forced = refresh and (not only or tool_id in only)
        if desired is not None:
            if existing is not None and existing.get("version") == desired and not forced:
                reused[tool_id] = existing
                continue
            wanted = desired
        elif existing is not None and (tool["update_policy"] != "review" or not forced):
            reused[tool_id] = existing
            continue
        elif tool["update_policy"] != "review":
            raise ValueError(f"{tool_id}: set version.ref for the first lock")
        else:
            wanted = ""
        if name in pending and pending[name] != wanted:
            raise ValueError(f"{name}: conflicting APT version requests")
        if any(entry.get("package") == name for entry in reused.values()):
            raise ValueError(f"{name}: conflicting APT version requests")
        pending[name] = wanted
    return reused, pending


def parse_apt_metadata(output, specs, *, allow_missing=False):
    sections = re.split(r"^@package ([a-z0-9][a-z0-9+.-]+)\n", output, flags=re.M)
    packages = {}
    for name, section in zip(sections[1::2], sections[2::2]):
        if section.strip() == "@missing":
            if allow_missing:
                continue
            raise ValueError(f"{name}: locked package version is unavailable; review with make check-update")
        meta, uri = section.strip().rsplit("\n", 1)
        fields = shlex.split(uri)
        if len(fields) != 4 or not fields[3].startswith("SHA256:"):
            raise ValueError(f"{name}: expected an authenticated APT download with SHA-256")
        digest = matching(fields[3][7:], SHA256, f"{name} SHA-256")
        records = set()
        for stanza in re.split(r"\n\s*\n", meta):
            record = dict(re.findall(r"^([\w-]+): (.*)$", stanza, re.M))
            if record.get("Package") == name and record.get("SHA256") == digest:
                records.add((record.get("Architecture"), record.get("Version")))
        if len(records) != 1 or name in packages:
            raise ValueError(f"{name}: download does not match a unique APT index entry")
        arch, version = records.pop()
        if arch not in (ARCH, "all") or (specs.get(name) and specs[name] != version):
            raise ValueError(f"{name}: unexpected package architecture or version")
        packages[name] = {
            "type": "apt", "package": name, "architecture": arch,
            "version": matching(version, VERSION, f"{name} version"), "sha256": digest,
        }
    if not packages.keys() <= specs.keys() or (not allow_missing and packages.keys() != specs.keys()):
        raise ValueError("APT lookup returned a different package set")
    return packages


def lookup_apt(base, specs, *, allow_missing=False):
    if not specs:
        return {}
    output = docker(
        "run", "--rm", "--platform", PLATFORM, "--user", "0", "--entrypoint", "/bin/sh",
        base, "-eu", "-c", APT_LOOKUP, "lock",
        *(f"{name}={version}" for name, version in specs.items()), capture=True,
    )
    return parse_apt_metadata(output, specs, allow_missing=allow_missing)


def environment_lock(registry):
    """Lock the Kali baseline only; the Conda installer is recorded in the tool lock."""
    return {
        "kind": "environment-lock", "schema_version": 2, "platform": PLATFORM,
        "base_image": resolve_base(registry.image),
    }


def validated_environment(path, registry):
    if not path.exists():
        raise ValueError(f"{path.name} is missing; run make lock SCOPE=environment")
    lock = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(lock, dict) or set(lock) != {"kind", "schema_version", "platform", "base_image"} or (
        lock["kind"], lock["schema_version"], lock["platform"]
    ) != ("environment-lock", 2, PLATFORM):
        raise ValueError(f"{path.name}: expected a v2 environment lock ({PLATFORM}); run make lock SCOPE=environment")
    image, separator, digest = registry.image.partition("@")
    suffix = re.escape(digest) if separator else f"sha256:{SHA256}"
    matching(lock["base_image"], f"{re.escape(image)}@{suffix}", "locked base image")
    return lock


def check_environment_tools(environment, previous_tools):
    apt = {tool_id: entry for tool_id, entry in previous_tools.items() if entry.get("type") == "apt"}
    specs = {entry["package"]: entry["version"] for entry in apt.values()}
    available = lookup_apt(environment["base_image"], specs, allow_missing=True)
    for tool_id, entry in sorted(apt.items()):
        if available.get(entry["package"]) != entry:
            print(f"{tool_id}: {entry['package']}={entry['version']} is unavailable or changed in the candidate environment",
                  file=sys.stderr)


def tool_lock(registry, environment, previous, *, refresh=False, only=()):
    apt_tools = [tool for tool in registry.tools if tool["source_type"] == "apt"]
    other_tools = [tool for tool in registry.tools if tool["source_type"] != "apt"]
    previous_tools = previous.get("tools", {})
    if previous.get("schema_version") == 1:
        previous_tools = dict(previous.get("sources", {}))
        for tool in apt_tools:
            name = tool["package"]
            if name in previous.get("packages", {}):
                previous_tools[tool["tool_id"]] = {"package": name, **previous["packages"][name]}
    selected = frozenset(only)
    reused, pending = apt_plan(apt_tools, previous_tools, refresh, selected)
    packages = lookup_apt(environment["base_image"], pending)
    locked = sources.resolve_sources(other_tools, previous_tools, refresh=refresh, only=selected)
    locked.update(reused)
    for tool in apt_tools:
        if tool["package"] in packages:
            locked[tool["tool_id"]] = packages[tool["package"]]
    missing = {tool["tool_id"] for tool in apt_tools} - locked.keys()
    if missing:
        raise ValueError(f"lock is missing resolved packages for {', '.join(sorted(missing))}")
    lock = {"kind": "tool-lock", "schema_version": 3, "platform": PLATFORM, "tools": locked}
    if registry.conda_installer is not None:
        lock["conda"] = registry.conda_installer
    return lock


def generate_lock(registry, approved, candidate, *, refresh=False, only=()):
    previous_text = approved.read_text(encoding="utf-8") if approved.exists() else ""
    if approved == ENVIRONMENT_LOCK:
        lock = environment_lock(registry)
        if LOCK.exists():
            check_environment_tools(lock, json.loads(LOCK.read_text(encoding="utf-8")).get("tools", {}))
    else:
        environment = validated_environment(ENVIRONMENT_LOCK, registry)
        previous = json.loads(previous_text) if previous_text else {}
        lock = tool_lock(registry, environment, previous, refresh=refresh, only=only)
    write_json(candidate, lock)
    sys.stdout.writelines(difflib.unified_diff(
        previous_text.splitlines(keepends=True), json_text(lock).splitlines(keepends=True),
        fromfile=str(approved.relative_to(ROOT)), tofile=str(candidate.relative_to(ROOT)),
    ))
    print(f"Candidate saved to {candidate.relative_to(ROOT)}")


def validated_lock(path, tools, conda=None):
    if not path.exists():
        raise ValueError(f"{path.name} is missing; generate and review a candidate with make lock")
    lock = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(lock, dict)
        or not {"kind", "schema_version", "platform", "tools"} <= lock.keys()
        or lock.keys() - {"kind", "schema_version", "platform", "tools", "conda"}
        or (lock["kind"], lock["schema_version"], lock["platform"]) != ("tool-lock", 3, PLATFORM)
    ):
        raise ValueError(f"{path.name}: expected a v3 tool lock ({PLATFORM}); run make lock")
    if lock.get("conda") != conda:
        raise ValueError(f"{path.name}: Conda installer differs from environment.conda; run make lock")
    entries = lock["tools"]
    if not isinstance(entries, dict) or entries.keys() != {tool["tool_id"] for tool in tools}:
        raise ValueError(f"{path.name}: lock does not match the selected tools; run make lock")
    apt_packages = {}
    for tool in tools:
        tool_id = tool["tool_id"]
        entry = entries[tool_id]
        if tool["source_type"] != "apt":
            sources.validate_source(tool, entry)
            continue
        if not isinstance(entry, dict) or set(entry) != {"type", "package", "architecture", "version", "sha256"} or (
            entry["type"] != "apt" or entry["package"] != tool["package"] or entry["architecture"] not in (ARCH, "all")
        ):
            raise ValueError(f"{tool_id}: locked APT package differs from the registry")
        version = matching(entry["version"], VERSION, f"{tool_id} locked version")
        matching(entry["sha256"], SHA256, f"{tool_id} locked SHA-256")
        if tool["version_ref"] is not None and version != tool["version_ref"]:
            raise ValueError(f"{tool_id}: locked package version differs from version.ref")
        name = entry["package"]
        if apt_packages.setdefault(name, entry) != entry:
            raise ValueError(f"{name}: conflicting APT package locks")
    return lock


def stage_conda(folder, installer):
    folder.mkdir()
    if installer is None:
        return
    digest = installer["sha256"]
    artifact = folder / "miniforge.sh"
    cached = ROOT / ".cache/conda" / digest
    if cached.is_file() and file_sha256(cached) == digest:
        shutil.copyfile(cached, artifact)
    else:
        sources.download_release(installer["url"], digest, artifact)
    (folder / "SHA256SUMS").write_text(f"{digest}  miniforge.sh\n", encoding="utf-8")


def python_spec(tool):
    """Describe the isolated environment for install-recipes.sh: venv:3.11, conda:3.11 or -."""
    python = tool.get("python")
    if python is None:
        return "-"
    name = "venv" if tool["runtime_type"] == "python-venv" else tool["runtime_type"]
    return f"{name}:{python}"


def python_env(value=None):
    """Resolve the environment choice from the argument or the PYTHON_ENV variable."""
    choice = value or os.environ.get("PYTHON_ENV") or "auto"
    if choice not in PYTHON_ENVS:
        raise ValueError(f"python env: expected one of {', '.join(PYTHON_ENVS)}")
    return choice


def verify_timeout(value=None):
    """Resolve the per-tool check limit in seconds; zero removes the limit."""
    raw = (os.environ.get("VERIFY_TIMEOUT") or DEFAULT_VERIFY_TIMEOUT) if value is None else value
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        raise ValueError("verify timeout: expected an integer number of seconds")
    if seconds < 0:
        raise ValueError("verify timeout: expected a non-negative number of seconds")
    return seconds


def wordlists(value=None):
    """Resolve how many dictionary packages to install; none is the default."""
    choice = value or os.environ.get("WORDLISTS") or "none"
    if choice not in WORDLIST_SETS:
        raise ValueError(f"wordlists: expected one of {', '.join(WORDLIST_SETS)}")
    return choice


def apt_mirror(value=None):
    """Resolve the Kali mirror used during package installation."""
    mirror = os.environ.get("APT_MIRROR", "") if value is None else value
    if not mirror:
        return ""
    mirror = matching(mirror, MIRROR, "APT mirror")
    return mirror if mirror.endswith("/") else f"{mirror}/"


def apply_python_env(registry, choice):
    """Override declared Python runtimes so one configuration can be built either way."""
    if choice == "auto":
        return registry
    if choice == "conda" and registry.conda_installer is None:
        raise ValueError("python env: conda requires environment.conda")
    tools = []
    for tool in registry.tools:
        if tool["runtime_type"] not in ("python-venv", "conda"):
            tools.append(tool)
            continue
        tool = dict(tool)
        python = tool["python"]
        if choice == "venv":
            tool["runtime_type"] = "python-venv"
            tool["runtime_packages"] = [f"python{python}", f"python{python}-venv"]
        else:
            tool["runtime_type"] = "conda"
            tool.pop("runtime_packages", None)
        tools.append(tool)
    return registry._replace(tools=tools)


def prepare_context(context, lock, registry, environment, wordlist_set=None):
    shutil.copyfile(ROOT / "Dockerfile", context / "Dockerfile")
    for filename in ("install-core.sh", "install-recipes.sh", "install-conda.sh", "ktools-welcome.sh", "sudoers-kali"):
        shutil.copyfile(ROOT / "docker" / filename, context / filename)
    shutil.copyfile(ROOT / "manager/inventory.py", context / "ktools")
    bundle = context / "sources"
    bundle.mkdir()
    stage_conda(context / "conda", lock.get("conda"))

    entries = lock["tools"]
    packages = {entry["package"]: entry for entry in entries.values() if entry["type"] == "apt"}
    package_plan = (
        f"{name}\t{entry['architecture']}\t{entry['version']}\t{entry['sha256']}\n"
        for name, entry in sorted(packages.items())
    )
    (context / "packages.lock.tsv").write_text("".join(package_plan), encoding="utf-8")
    runtime_packages = {"python3", *registry.environment_packages, *WORDLIST_SETS[wordlist_set or wordlists()]}
    runtime_packages.update(package for tool in registry.tools for package in tool.get("runtime_packages", []))
    runtime_packages.difference_update(packages)
    (context / "runtime-packages").write_text("".join(f"{name}\n" for name in sorted(runtime_packages)), encoding="utf-8")

    records = []
    with (
        (context / "verify-core.sh").open("w", encoding="utf-8") as checks,
        (bundle / "plan.tsv").open("w", encoding="utf-8") as plan,
    ):
        checks.write("set -u\nfailed=0\ndetails=\n")
        checks.write("report() { printf 'Verification failed: %s (%s)\\n' \"$1\" \"$2\" >&2; "
                     "details=\"$details $1($2)\"; failed=1; }\n")
        checks.write("/usr/bin/python3 -I -c 'import sys; assert sys.prefix == \"/usr\"' || report python3 runtime\n")
        if lock.get("conda") is not None:
            checks.write('conda run --no-capture-output -p /opt/conda python -I -c '
                         '\'import sys; assert sys.prefix == "/opt/conda"\' || report conda runtime\n')
        limit = verify_timeout()
        for tool in registry.tools:
            tool_id = tool["tool_id"]
            entry = entries[tool_id]
            source_type = entry["type"]
            python = tool.get("python")
            source = {"type": source_type}
            if source_type == "apt":
                version = entry["version"]
                source["package"] = entry["package"]
            else:
                version = entry.get("commit", entry["ref"])
                destination = bundle / tool_id
                destination.mkdir()
                sources.stage_source(entry, destination)
                if "recipe" in tool:
                    shutil.copytree(ROOT / "recipes" / tool_id, destination / "recipe")
                fields = [tool_id, source_type, tool["install_type"], tool["entrypoint"][0], python_spec(tool)]
                plan.write("\t".join(fields) + "\n")
            quoted_id = shlex.quote(tool_id)
            checks.write(f"printf '%s\\n' {shlex.quote('Checking tool: ' + tool_id)} >&2\n")
            checks.write(f"if entrypoint=$(command -v -- {shlex.quote(tool['entrypoint'][0])}) "
                         '&& [ -f "$entrypoint" ] && [ -x "$entrypoint" ]; then\n')
            if tool["verify"]:
                prefix = f"timeout {limit} " if limit else ""
                checks.write(f"    {prefix}{shlex.join(tool['verify'])} || report {quoted_id} tool\n")
            else:
                checks.write("    :\n")
            checks.write("else\n")
            checks.write(f"    report {quoted_id} entrypoint\n")
            checks.write("fi\n")
            record = {
                "tool_id": tool_id, "source": source, "version": version, "entrypoint": tool["entrypoint"],
                "verification": "passed" if tool["verify"] else "entrypoint_only",
            }
            for field in ("category", "description"):
                if tool[field]:
                    record[field] = tool[field]
            if tool["name"] != tool_id:
                record["name"] = tool["name"]
            if python is not None:
                record["runtime"] = {
                    "type": tool["runtime_type"],
                    "environment": f"/opt/kali-pentest/environments/{tool_id}",
                }
            records.append(record)
        checks.write('[ "$failed" -eq 0 ] || { printf \'Tool verification failed:%s\\n\' "$details" >&2; exit 1; }\n')
    (context / "tools.json").write_text(json_text({
        "kind": "tool-inventory", "schema_version": 2, "target": "core", "platform": PLATFORM,
        "tools": records, "external_runtimes": registry.external_runtimes,
    }), encoding="utf-8")


def run_candidate(image_id, *args, capture=False):
    return docker(
        "run", "--rm", "--platform", PLATFORM, "--network", "none",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--entrypoint", "/bin/sh", image_id, *args, capture=capture,
    )


def build_image(image, lock, registry, environment, python_env="auto", wordlist_set=None):
    matching(image, r"[A-Za-z0-9][A-Za-z0-9._/:-]*", "output image tag")
    base = environment["base_image"]
    base_tag = base.split("@", 1)[0]
    if image.removeprefix("docker.io/") == base_tag.removeprefix("docker.io/"):
        raise ValueError("Output must be tagged separately from the base image")
    build_inputs = input_digest(registry)
    build_id = uuid.uuid4().hex
    candidate = f"kali-tool-images:candidate-{build_id}"
    dictionaries = wordlist_set or wordlists()
    mirror = apt_mirror()
    with tempfile.TemporaryDirectory(prefix="kali-core-") as directory:
        context = Path(directory)
        prepare_context(context, lock, registry, environment, dictionaries)
        arguments = ["--build-arg", f"BASE_IMAGE={base}"]
        if mirror:
            arguments += ["--build-arg", f"APT_MIRROR={mirror}"]
        docker(
            "buildx", "build", "--load", "--platform", PLATFORM, "--tag", candidate,
            *arguments, str(context),
        )
    try:
        image_id = docker("image", "inspect", "--format", "{{.Id}}", candidate, capture=True).strip()
        matching(image_id, f"sha256:{SHA256}", "candidate image ID")
        run_candidate(image_id, "-eu", "-c", RUNTIME_CHECK)
        run_candidate(image_id, "-ec", "ktools verify >/dev/null")
        content = run_candidate(image_id, "-ec", "ktools export --json", capture=True)
        destination = ROOT / "inventory" / build_id / "core" / PLATFORM.replace("/", "-")
        destination.mkdir(parents=True)
        (destination / "tools.json").write_text(content, encoding="utf-8")
        manifest = read_manifest(destination / "tools.json")
        if manifest["target"] != "core" or manifest["platform"] != PLATFORM:
            raise ValueError("candidate inventory does not match its build target")
        write_json(destination / "build.json", {
            "kind": "build-record", "schema_version": 2, "image": image, "image_id": image_id,
            "environment_lock_sha256": lock_digest(environment), "tool_lock_sha256": lock_digest(lock),
            "build_inputs_sha256": build_inputs, "install_network": INSTALL_NETWORK,
            "python_env": python_env, "wordlists": dictionaries,
            "apt_mirror": mirror or "default", "verification": "passed",
        })
        docker("image", "tag", image_id, image)
        print(f"{image} ({image_id})\nInventory: {destination.relative_to(ROOT)}")
    finally:
        docker("image", "rm", candidate, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "lock", "approve-lock", "build"))
    parser.add_argument("--target", default="core")
    parser.add_argument("--scope", choices=("tools", "environment"), default="tools")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--tool", action="append", default=[], dest="only", metavar="TOOL_ID",
                        help="re-resolve only these tools")
    parser.add_argument("--image")
    parser.add_argument("--python-env", choices=PYTHON_ENVS,
                        help="override declared Python runtimes (default: PYTHON_ENV or auto)")
    args = parser.parse_args()
    try:
        choice = python_env(args.python_env)
        registry = apply_python_env(load_registry(target=args.target), choice)
        approved = ENVIRONMENT_LOCK if args.scope == "environment" else LOCK
        candidate = approved.with_suffix(".candidate.json")
        if args.action == "lock":
            unknown = set(args.only) - {tool["tool_id"] for tool in registry.tools}
            if unknown:
                raise ValueError(f"--tool: unknown tool ID {', '.join(sorted(unknown))}")
            if args.scope == "environment" and args.only:
                raise ValueError("--tool: only applies to the tool lock")
        if args.action == "check":
            validated_environment(ENVIRONMENT_LOCK, registry)
            validated_lock(LOCK, registry.tools, registry.conda_installer)
            print(f"core ({PLATFORM}): {', '.join(tool['tool_id'] for tool in registry.tools) or 'no tools selected'}")
        elif args.action == "lock":
            generate_lock(registry, approved, candidate, refresh=args.refresh, only=args.only)
        elif args.action == "approve-lock":
            lock = (validated_environment(candidate, registry) if args.scope == "environment"
                    else validated_lock(candidate, registry.tools, registry.conda_installer))
            write_json(approved, lock)
            print(f"Approved lock saved to {approved.relative_to(ROOT)}")
        else:
            output = args.image or "kali-tool-images:core-0.7.1"
            environment = validated_environment(ENVIRONMENT_LOCK, registry)
            lock = validated_lock(LOCK, registry.tools, registry.conda_installer)
            build_image(output, lock, registry, environment, choice)
    except (OSError, ValueError, yaml.YAMLError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    main()
