"""Resolve and build a Core image from an approved lock."""

import argparse
import difflib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid

import yaml

from . import conda, sources
from .inventory import read_manifest
from .registry import PLATFORM, ROOT, SHA256, VERSION, input_digest, load_registry, matching


LOCK = ROOT / "locks/tools.lock.json"
CANDIDATE = LOCK.with_name("tools.lock.candidate.json")
ARCH = PLATFORM.split("/")[1]
APT_URI = r"https?://[^\s]+"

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
    apt-cache show "$package=$version"
    apt-get -o Acquire::ForceHash=sha256 --print-uris download "$package=$version"
done
"""

RUNTIME_CHECK = """
[ "$(id -u)" -ne 0 ]
[ "$PWD" = /workspace ]
[ "$(command -v python3)" = /usr/bin/python3 ]
probe=$(mktemp /workspace/.core-check.XXXXXX)
rm -- "$probe"
for file in tools.json packages.tsv; do
    path=/opt/kali-pentest/inventory/$file
    [ -r "$path" ] && [ ! -w "$path" ] || exit 1
done
"""


def docker(*args, capture=False, check=True):
    command = ["docker", *args]
    result = subprocess.run(command, check=check, text=True, stdout=subprocess.PIPE if capture else None)
    return result.stdout


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_lock(path, lock):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        file.write(json_text(lock))
        temporary = Path(file.name)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_base(image):
    manifest = json.loads(docker("buildx", "imagetools", "inspect", "--format", "{{json .Manifest}}", image, capture=True))
    if "manifests" in manifest:
        matches = [
            entry["digest"] for entry in manifest["manifests"]
            if entry.get("platform", {}).get("os") == "linux"
            and entry["platform"].get("architecture") == ARCH
        ]
        if len(matches) != 1:
            raise ValueError(f"{image}: expected exactly one manifest for {PLATFORM}")
        digest = matches[0]
    else:
        digest = manifest.get("digest")
    matching(digest, f"sha256:{SHA256}", f"{image} digest")
    return f"{image.split('@', 1)[0]}@{digest}"


def apt_specs(tools, previous):
    specs = {}
    for tool in tools:
        name = tool["package"]
        desired = tool["version_ref"] or ""
        if tool["update_policy"] != "review" and not desired:
            existing = previous.get(name)
            if existing is None:
                raise ValueError(f"{tool['tool_id']}: set version.ref for the first lock")
            desired = existing["version"]
        if name in specs and specs[name] != desired:
            raise ValueError(f"{name}: conflicting APT version requests")
        specs[name] = desired
    return specs


def runtime_packages(tools):
    return {"python3"} | {package for tool in tools for package in tool.get("runtime_packages", [])}


def lock_paths(target):
    if target != "core":
        raise ValueError(f"{target}: Core is the only build target")
    return LOCK, CANDIDATE


def parse_apt_metadata(output, specs):
    sections = re.split(r"^@package ([a-z0-9][a-z0-9+.-]+)\n", output, flags=re.M)
    packages = {}
    for name, section in zip(sections[1::2], sections[2::2]):
        meta, uri = section.strip().rsplit("\n", 1)
        fields = shlex.split(uri)
        if len(fields) != 4 or not fields[3].startswith("SHA256:"):
            raise ValueError(f"{name}: expected an authenticated APT download URI with SHA-256")
        source = matching(fields[0], APT_URI, f"{name} APT artifact URL")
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
            "architecture": arch,
            "version": matching(version, VERSION, f"{name} version"),
            "sha256": digest,
            "artifact_url": source,
        }
    if set(packages) != set(specs):
        raise ValueError("APT lookup returned a different package set")
    return packages


def generate_lock(image, tools, target="core", *, external_runtimes=None, refresh_conda=False):
    approved, candidate = lock_paths(target)
    previous_text = approved.read_text(encoding="utf-8") if approved.exists() else ""
    previous = json.loads(previous_text) if previous_text else {}
    apt_tools = [tool for tool in tools if tool["source_type"] == "apt"]
    external_tools = [tool for tool in tools if tool["source_type"] in ("git", "release")]
    specs = apt_specs(apt_tools, previous.get("packages", {}))
    for package in sorted(runtime_packages(tools)):
        specs.setdefault(package, "")
    base = resolve_base(image)
    packages = {}
    if specs:
        output = docker(
            "run", "--rm", "--platform", PLATFORM, "--user", "0", "--entrypoint", "/bin/sh", base,
            "-eu", "-c", APT_LOOKUP, "lock", *(f"{name}={version}" for name, version in specs.items()),
            capture=True,
        )
        packages = parse_apt_metadata(output, specs)
    external = sources.resolve_sources(external_tools, previous.get("sources", {}))
    prior_conda = previous.get("conda", {}) if previous.get("base_image") == base and not refresh_conda else {}
    lock = {
        "schema_version": 1,
        "target": target,
        "platform": PLATFORM,
        "base_image": base,
        "inputs_sha256": input_digest(image, tools, target),
        "packages": packages,
        "sources": external,
        "external_runtimes": external_runtimes,
        "conda": conda.resolve(base, tools, docker, prior_conda),
    }
    write_lock(candidate, lock)
    sys.stdout.writelines(difflib.unified_diff(
        previous_text.splitlines(keepends=True), json_text(lock).splitlines(keepends=True),
        fromfile=str(approved.relative_to(ROOT)), tofile=str(candidate.relative_to(ROOT)),
    ))
    print(f"Candidate saved to {candidate.relative_to(ROOT)}")


def validated_lock(path, image, tools, target="core", *, external_runtimes=None):
    if not path.exists():
        raise ValueError(f"{path.name} is missing; generate and review a candidate with make lock TARGET={target}")
    lock = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(lock, dict) or (
        lock.get("schema_version"), lock.get("target"), lock.get("platform")
    ) != (1, target, PLATFORM):
        raise ValueError(f"{path.name}: expected a v1 lock for {target} ({PLATFORM})")
    if (
        lock.get("inputs_sha256") != input_digest(image, tools, target)
        or lock.get("external_runtimes") != external_runtimes
    ):
        raise ValueError(f"{path.name}: build inputs changed; run make lock TARGET={target} and review the new candidate")
    source = image.split("@", 1)[0]
    matching(lock.get("base_image"), rf"{re.escape(source)}@sha256:{SHA256}", "locked base image")
    apt_tools = [tool for tool in tools if tool["source_type"] == "apt"]
    external_tools = [tool for tool in tools if tool["source_type"] in ("git", "release")]
    packages = lock.get("packages")
    expected_packages = {tool["package"] for tool in apt_tools} | runtime_packages(tools)
    if not isinstance(packages, dict) or set(packages) != expected_packages:
        raise ValueError(f"{path.name}: package set does not match the selected tools")
    for name, metadata in packages.items():
        if not isinstance(metadata, dict) or metadata.get("architecture") not in (ARCH, "all"):
            raise ValueError(f"{name}: invalid locked package architecture")
        matching(metadata.get("version"), VERSION, f"{name} locked version")
        matching(metadata.get("sha256"), SHA256, f"{name} locked SHA-256")
        matching(metadata.get("artifact_url"), APT_URI, f"{name} locked artifact URL")
    for tool in apt_tools:
        pin = tool["version_ref"]
        if pin is not None and packages[tool["package"]]["version"] != pin:
            raise ValueError(f"{tool['tool_id']}: locked package version differs from version.ref")
    external = lock.get("sources", {})
    if not isinstance(external, dict) or set(external) != {tool["tool_id"] for tool in external_tools}:
        raise ValueError(f"{path.name}: source set does not match the selected tools")
    for tool in external_tools:
        sources.validate_source(tool, external[tool["tool_id"]])
    conda.validate_lock(lock.get("conda"), tools)
    return lock


def prepare_context(context, lock, tools):
    # Stage only the files consumed by the build.
    shutil.copyfile(ROOT / "Dockerfile", context / "Dockerfile")
    shutil.copyfile(ROOT / "docker/install-core.sh", context / "install-core.sh")
    shutil.copyfile(ROOT / "docker/install-recipes.sh", context / "install-recipes.sh")
    shutil.copyfile(ROOT / "docker/install-conda.sh", context / "install-conda.sh")
    shutil.copyfile(ROOT / "manager/inventory.py", context / "ktools")
    bundle = context / "sources"
    bundle.mkdir()
    conda_lock = lock.get("conda", {})
    conda.stage_bundle(context / "conda", conda_lock)
    packages = lock["packages"]
    with (context / "packages.lock.tsv").open("w", encoding="utf-8") as file:
        for name, package in sorted(packages.items()):
            file.write(f"{name}\t{package['architecture']}\t{package['version']}\t{package['sha256']}\n")

    records = []
    with (
        (context / "verify-core.sh").open("w", encoding="utf-8") as file,
        (bundle / "plan.tsv").open("w", encoding="utf-8") as plan,
    ):
        file.write("set -eu\n")
        for tool in tools:
            tool_id = tool["tool_id"]
            python = tool.get("python")
            conda_packages = conda_lock.get("environments", {}).get(tool_id)
            if tool["source_type"] == "apt":
                package = packages[tool["package"]]
                source = {"type": "apt", "package": tool["package"], "artifact_url": package["artifact_url"]}
                version = package["version"]
                architecture = package["architecture"]
            elif tool["source_type"] == "conda":
                package = conda_packages[tool["package"]]
                source = {"type": "conda", "package": tool["package"], **package}
                version = package["version"]
                architecture = "all" if "/noarch/" in package["url"] else ARCH
            else:
                source = lock["sources"][tool_id]
                version = source.get("commit", source["ref"])
                architecture = ARCH
                destination = bundle / tool_id
                destination.mkdir()
                sources.stage_source(source, destination)
                if "recipe" in tool:
                    shutil.copyfile(ROOT / tool["recipe"], destination / "install.sh")
            if tool["source_type"] != "apt" or python is not None:
                fields = [tool_id, source["type"], tool["install_type"], tool["entrypoint"][0], python or "-"]
                if conda_packages is not None:
                    fields.append(tool.get("conda_command", "python"))
                plan.write("\t".join(fields) + "\n")
            runtime = {"type": tool["runtime_type"], "entrypoint": tool["entrypoint"]}
            if python is not None:
                runtime.update(
                    python=python, environment=f"/opt/kali-pentest/environments/{tool_id}",
                    packages={name: packages[name]["version"] for name in tool["runtime_packages"]},
                )
            if conda_packages is not None:
                runtime.update(
                    python=conda_packages["python"]["version"], environment=f"/opt/kali-pentest/environments/{tool_id}",
                    miniforge=conda_lock["installer"]["version"],
                    packages={
                        name: {key: record[key] for key in ("version", "build", "sha256")}
                        for name, record in conda_packages.items()
                    },
                )
            file.write(f"printf '%s\\n' {shlex.quote('Checking tool: ' + tool_id)} >&2\n")
            file.write(f"entrypoint=$(command -v -- {shlex.quote(tool['entrypoint'][0])})\n")
            file.write('[ -f "$entrypoint" ] && [ -x "$entrypoint" ] || exit 1\n')
            if tool["verify"]:
                file.write(f"command -- {shlex.join(tool['verify'])}\n")
            # The Dockerfile installs this record only after the locked package and entrypoint checks pass.
            records.append({
                "tool_id": tool_id,
                "name": tool["name"],
                "category": tool["category"],
                "description": tool["description"],
                "lifecycle": tool["lifecycle"],
                "source": source,
                "version": version,
                "architecture": architecture,
                "install": tool["install_type"],
                "runtime": runtime,
                "installation_status": "installed",
                "verification_status": "passed" if tool["verify"] else "not_run",
                "verification_command": tool["verify"],
            })
    (context / "verify-core.sh").chmod(0o644)
    (context / "tools.json").write_text(json_text({
        "schema_version": 1, "platform": PLATFORM, "target": lock["target"], "tools": records,
        "external_runtimes": lock.get("external_runtimes") or {"legacy": {"status": "not_configured", "tools": []}},
    }), encoding="utf-8")


def run_candidate(image_id, *args, capture=False):
    return docker(
        "run", "--rm", "--platform", PLATFORM, "--network", "none",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--entrypoint", "/bin/sh", image_id, *args, capture=capture,
    )


def build_image(image, lock, tools):
    matching(image, r"[A-Za-z0-9][A-Za-z0-9._/:-]*", "output image tag")
    base_tag = lock["base_image"].split("@", 1)[0]
    if image.removeprefix("docker.io/") == base_tag.removeprefix("docker.io/"):
        raise ValueError("Output must be tagged separately from the base image")
    build_id = uuid.uuid4().hex
    target = lock["target"]
    candidate = f"kali-tool-images:candidate-{build_id}"
    with tempfile.TemporaryDirectory(prefix=f"kali-{target}-") as directory:
        context = Path(directory)
        prepare_context(context, lock, tools)
        docker(
            "buildx", "build", "--load", "--platform", PLATFORM, "--tag", candidate,
            "--build-arg", f"BASE_IMAGE={lock['base_image']}", str(context),
        )
    try:
        image_id = docker("image", "inspect", "--format", "{{.Id}}", candidate, capture=True).strip()
        matching(image_id, f"sha256:{SHA256}", "candidate image ID")
        smoke = RUNTIME_CHECK
        if any(tool["source_type"] == "apt" and tool["entrypoint"] == ["jq"] for tool in tools):
            smoke += """\n[ "$(printf '{\"answer\":42}\\n' | jq -r '.answer')" = 42 ]\n"""
        run_candidate(image_id, "-eu", "-c", smoke)
        run_candidate(image_id, "-ec", "ktools verify >/dev/null")
        files = {
            name: run_candidate(image_id, "-ec", 'cat "$1"', "export", f"/opt/kali-pentest/inventory/{name}", capture=True)
            for name in ("tools.json", "packages.tsv")
        }
        destination = ROOT / "inventory" / build_id / target / PLATFORM.replace("/", "-")
        destination.mkdir(parents=True)
        for name, content in files.items():
            (destination / name).write_text(content, encoding="utf-8")
        manifest = read_manifest(destination / "tools.json")
        if manifest["target"] != target or manifest["platform"] != PLATFORM:
            raise ValueError("candidate inventory does not match its build target")
        write_lock(destination / "build.json", {
            "schema_version": 1, "build_id": build_id, "target": target, "platform": PLATFORM,
            "image_id": image_id, "image": image, "lock": lock, "verification": "passed",
        })
        docker("image", "tag", image_id, image)
        print(f"{image} ({image_id})\nInventory: {destination.relative_to(ROOT)}")
    finally:
        docker("image", "rm", candidate, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "lock", "approve-lock", "build"))
    parser.add_argument("--target", default="core")
    parser.add_argument("--image")
    parser.add_argument("--refresh-conda", action="store_true")
    args = parser.parse_args()
    try:
        image, tools, external = load_registry(target=args.target)
        approved, candidate = lock_paths(args.target)
        if args.action == "check":
            print(f"{args.target} ({PLATFORM}): {', '.join(tool['tool_id'] for tool in tools) or 'no tools selected'}")
        elif args.action == "lock":
            generate_lock(image, tools, args.target, external_runtimes=external, refresh_conda=args.refresh_conda)
        elif args.action == "approve-lock":
            write_lock(approved, validated_lock(candidate, image, tools, args.target, external_runtimes=external))
            print(f"Approved lock saved to {approved.relative_to(ROOT)}")
        else:
            output = args.image or "kali-tool-images:core-0.6.0"
            build_image(output, validated_lock(approved, image, tools, args.target, external_runtimes=external), tools)
    except (OSError, ValueError, yaml.YAMLError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    main()
