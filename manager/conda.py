"""Resolve platform-specific Conda packages and stage verified offline inputs."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import tempfile
from urllib.parse import urlsplit

from . import sources
from .inventory import file_sha256
from .registry import CONDA_PACKAGE, PLATFORM, ROOT, SHA256, https_url, matching


CACHE = ROOT / ".cache/conda"
FILENAME = r"[a-zA-Z0-9_.+-]+\.(?:conda|tar\.bz2)"


def requirements(tool):
    environment = tool["conda"]
    specs = [f"python={environment['python']}", *environment["dependencies"]]
    if tool["source_type"] == "conda" and tool["package"] != "python":
        specs.append(tool["package"])
    return specs


def requests(tools):
    return {
        tool["tool_id"]: {"channels": tool["conda"]["channels"], "specs": requirements(tool)}
        for tool in tools
    }


def cached_artifact(record):
    digest = matching(record["sha256"], SHA256, "Conda artifact SHA-256")
    CACHE.mkdir(parents=True, exist_ok=True)
    artifact = CACHE / digest
    if artifact.is_file() and file_sha256(artifact) == digest:
        return artifact
    with tempfile.TemporaryDirectory(prefix="download-", dir=CACHE) as directory:
        candidate = Path(directory) / "artifact"
        sources.download_release(record["url"], digest, candidate)
        os.replace(candidate, artifact)
    return artifact


def parse_resolution(data):
    actions = data["actions"]
    packages = {}
    for item in actions.get("FETCH", []):
        name = item["name"]
        if name in packages:
            raise ValueError(f"{name}: duplicate package in Conda resolution")
        packages[name] = {key: item[key] for key in ("version", "build", "url", "sha256")}
    links = {(item["name"], item["version"], item["build_string"]) for item in actions["LINK"]}
    if links != {(name, record["version"], record["build"]) for name, record in packages.items()}:
        raise ValueError("Conda resolution did not return an artifact for every linked package")
    return packages


def validate_lock(lock, tools):
    selected = [tool for tool in tools if "conda" in tool]
    if not selected:
        if lock:
            raise ValueError("Conda lock has no matching selected environments")
        return
    installer = selected[0]["conda"]["installer"]
    if not isinstance(lock, dict) or lock.get("installer") != installer:
        raise ValueError("Conda installer lock differs from the registry")
    if lock.get("requests") != requests(selected):
        raise ValueError("Conda environment requests differ from the registry")
    environments = lock.get("environments")
    if not isinstance(environments, dict) or environments.keys() != {tool["tool_id"] for tool in selected}:
        raise ValueError("Conda lock differs from the selected environment set")
    for tool in selected:
        tool_id = tool["tool_id"]
        settings = tool["conda"]
        packages = environments[tool_id]
        if not isinstance(packages, dict):
            raise ValueError(f"{tool_id}: expected locked Conda packages")
        for name, record in packages.items():
            matching(name, CONDA_PACKAGE, f"{tool_id} Conda package name")
            if not isinstance(record, dict) or set(record) != {"version", "build", "url", "sha256"}:
                raise ValueError(f"{tool_id}/{name}: invalid Conda package record")
            version = matching(record["version"], r"[a-zA-Z0-9_.+!-]+", f"{name} version")
            build = matching(record["build"], r"[a-zA-Z0-9_.+-]+", f"{name} build")
            matching(record["sha256"], SHA256, f"{name} SHA-256")
            url = https_url(record["url"], f"{name} artifact URL")
            filename = re.escape(f"{name}-{version}-{build}")
            suffix = rf"/(?:linux-64|noarch)/{filename}\.(?:conda|tar\.bz2)"
            if not any(re.fullmatch(re.escape(channel) + suffix, url) for channel in settings["channels"]):
                raise ValueError(f"{tool_id}/{name}: artifact does not match a declared channel or package identity")
        for spec in requirements(tool):
            name, *constraints = spec.split("=")
            record = packages.get(name, {})
            if not record or (constraints and not (
                record["version"] == constraints[0] or record["version"].startswith(constraints[0] + ".")
            )) or (len(constraints) == 2 and record["build"] != constraints[1]):
                raise ValueError(f"{tool_id}: missing or incompatible locked Conda package {spec}")


def resolve(base, tools, docker, previous):
    selected = [tool for tool in tools if "conda" in tool]
    if not selected:
        return {}
    installer = selected[0]["conda"]["installer"]
    requested = requests(selected)
    environments = {}
    if previous.get("installer") == installer:
        old_requests = previous.get("requests", {})
        old_environments = previous.get("environments", {})
        for tool_id, request in requested.items():
            if old_requests.get(tool_id) == request and tool_id in old_environments:
                environments[tool_id] = old_environments[tool_id]
    pending = [tool for tool in selected if tool["tool_id"] not in environments]
    if pending:
        environments.update(resolve_environments(base, pending, docker, installer))
    lock = {"installer": installer, "requests": requested, "environments": environments}
    validate_lock(lock, tools)
    return lock


def resolve_environments(base, tools, docker, installer):
    artifact = cached_artifact(installer)
    commands = [
        "bash /tmp/miniforge.sh -b -p /opt/conda >&2",
        "export CONDA_PKGS_DIRS=/tmp/conda-packages CONDA_ADD_PIP_AS_PYTHON_DEPENDENCY=false",
        "export CONDA_REPORT_ERRORS=false CONDA_NOTIFY_OUTDATED_CONDA=false",
    ]
    for tool in tools:
        tool_id = tool["tool_id"]
        channels = [arg for channel in tool["conda"]["channels"] for arg in ("--channel", channel)]
        command = [
            "/opt/conda/bin/conda", "create", "--json", "--dry-run", "--yes", "--no-default-packages",
            "--override-channels", "--strict-channel-priority", "--prefix", f"/tmp/conda-lock/{tool_id}",
            *channels, *requirements(tool),
        ]
        commands.append(f'if ! result=$({shlex.join(command)}); then printf "%s\\n" "$result" >&2; exit 1; fi')
        commands.append(r'''printf '%s\n---\n' "$result"''')
    output = docker(
        "run", "--rm", "--platform", PLATFORM, "--user", "0",
        "--mount", f"type=bind,src={artifact},dst=/tmp/miniforge.sh,readonly",
        "--entrypoint", "/bin/sh", base, "-eu", "-c", "\n".join(commands), capture=True,
    )
    resolutions = [record for record in output.split("\n---\n") if record.strip()]
    return {
        tool["tool_id"]: parse_resolution(json.loads(record))
        for tool, record in zip(tools, resolutions, strict=True)
    }


def stage_bundle(directory, lock):
    directory.mkdir()
    if not lock:
        return
    installer = lock["installer"]
    shutil.copyfile(cached_artifact(installer), directory / "miniforge.sh")
    checksums = [f"{installer['sha256']}  miniforge.sh"]
    artifacts = {}
    environments = lock["environments"]
    for tool_id, packages in sorted(environments.items()):
        lines = ["@EXPLICIT"]
        for record in packages.values():
            filename = matching(Path(urlsplit(record["url"]).path).name, FILENAME, "Conda archive filename")
            relative = f"packages/{record['sha256']}/{filename}"
            artifacts[relative] = record
            lines.append(f"file:///tmp/locked-conda/{relative}")
        (directory / f"{tool_id}.explicit").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=6) as executor:
        for relative, artifact in zip(artifacts, executor.map(cached_artifact, artifacts.values()), strict=True):
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(artifact, path)
            checksums.append(f"{artifacts[relative]['sha256']}  {relative}")
    (directory / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")
