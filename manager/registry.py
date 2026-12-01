"""Normalize the single-platform registry used by Core."""

import hashlib
import json
from pathlib import Path
import re
from typing import NamedTuple
from urllib.parse import urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/tools.yaml"
PLATFORM = "linux/amd64"
BUILD_DIRECTORIES = ("docker", "manager")
IMAGE_REF = r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*(?:@sha256:[0-9a-f]{64})?"
APT_PACKAGE = r"[a-z0-9][a-z0-9+.-]+"
VERSION = r"[0-9][a-zA-Z0-9.+:~\-]*"
SHA256 = r"[0-9a-f]{64}"
GIT_COMMIT = r"[0-9a-f]{40}"
LIFECYCLES = {"active", "experimental", "legacy", "deprecated", "archived"}
# Coarse categories keep ktools list --category usable as the registry grows.
CATEGORIES = (
    "cms", "dns", "exploit", "forensics", "network",
    "password", "tls", "traffic", "web", "windows",
)


class Registry(NamedTuple):
    image: str
    tools: list
    external_runtimes: dict
    conda_installer: dict | None
    environment_packages: tuple[str, ...] = ()


def mapping(value, fields, location):
    if not isinstance(value, dict) or value.keys() - set(fields.split()):
        raise ValueError(f"{location}: expected a mapping with fields {fields}")
    return value


def matching(value, pattern, location):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"{location}: invalid value {value!r}")
    return value


def argv(value, location):
    if (
        not isinstance(value, list)
        or not value
        or not value[0]
        or any(not isinstance(arg, str) or "\0" in arg or "\n" in arg or "\r" in arg for arg in value)
    ):
        raise ValueError(f"{location}: expected a command with string arguments")
    return value


def https_url(value, location):
    matching(value, r"https://[^\s]+", location)
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.username is not None or parsed.fragment:
        raise ValueError(f"{location}: expected HTTPS URL without credentials or a fragment")
    return value


def normalize_tool(tool, tool_id, lifecycle, location):
    source = mapping(tool.get("source"), "type package url sha256", f"{location}.source")
    version = mapping(tool.get("version", {}), "tracking ref", f"{location}.version")
    install = mapping(tool.get("install", {}), "type", f"{location}.install")
    runtime = mapping(tool.get("runtime"), "type entrypoint python", f"{location}.runtime")
    update = mapping(tool.get("update", {}), "policy", f"{location}.update")
    runtime_type = runtime.get("type", "native")
    if runtime_type not in ("native", "python-venv", "conda"):
        raise ValueError(f"{location}.runtime.type: expected native, python-venv or conda")

    policy = update.get("policy", "review")
    if policy not in ("review", "pinned", "manual"):
        raise ValueError(f"{location}.update.policy: expected review, pinned or manual")
    pin = version.get("ref")
    entrypoint = argv(runtime.get("entrypoint"), f"{location}.runtime.entrypoint")

    verification = None
    if "verify" in tool:
        verify = mapping(tool["verify"], "type command", f"{location}.verify")
        if verify.get("type") != "command":
            raise ValueError(f"{location}.verify.type: expected command")
        verification = argv(verify.get("command"), f"{location}.verify.command")

    for field in ("name", "category", "description"):
        if field in tool and not isinstance(tool[field], str):
            raise ValueError(f"{location}.{field}: expected a string")
    if "category" in tool and tool["category"] not in CATEGORIES:
        raise ValueError(f"{location}.category: expected one of {', '.join(CATEGORIES)}")

    normalized = {
        "source_type": source.get("type"),
        "install_type": install.get("type", "standard"),
        "tool_id": tool_id,
        "name": tool.get("name", tool_id),
        "category": tool.get("category"),
        "description": tool.get("description"),
        "lifecycle": lifecycle,
        "version_ref": pin,
        "update_policy": policy,
        "entrypoint": entrypoint,
        "verify": verification,
        "runtime_type": runtime_type,
    }
    if runtime_type in ("python-venv", "conda"):
        python = matching(runtime.get("python"), r"3(?:\.[0-9]+)?", f"{location}.runtime.python")
        normalized["python"] = python
        matching(entrypoint[0], r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", f"{location}.runtime.entrypoint")
        if runtime_type == "python-venv":
            interpreter = f"python{python}"
            normalized["runtime_packages"] = [interpreter, f"{interpreter}-venv"]
    elif "python" in runtime:
        raise ValueError(f"{location}.runtime.python: requires an isolated Python environment")

    if normalized["source_type"] == "apt":
        mapping(source, "type package", f"{location}.source")
        if version.get("tracking", "package") != "package" or normalized["install_type"] != "standard":
            raise ValueError(f"{location}: APT requires package tracking and standard installation")
        if pin is not None:
            matching(pin, VERSION, f"{location}.version.ref")
        normalized["package"] = matching(source.get("package", tool_id), APT_PACKAGE, f"{location}.source.package")
        if runtime_type != "native" or re.fullmatch(r"python3(?:\.[0-9]+)?(?:-venv)?", normalized["package"]):
            raise ValueError(f"{location}: Python interpreters and venv packages are runtime dependencies")
        return normalized

    if normalized["source_type"] not in ("git", "release"):
        raise ValueError(f"{location}.source.type: expected apt, git or release")
    matching(entrypoint[0], r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", f"{location}.runtime.entrypoint")
    normalized["url"] = https_url(source.get("url"), f"{location}.source.url")
    tracking = version.get("tracking")
    if normalized["source_type"] == "git":
        mapping(source, "type url", f"{location}.source")
        if tracking not in ("branch", "tag", "commit") or normalized["install_type"] != "recipe":
            raise ValueError(f"{location}: Git requires branch, tag or commit tracking and a recipe")
        pattern = GIT_COMMIT if tracking == "commit" else r"[0-9A-Za-z][0-9A-Za-z._/-]*"
        matching(pin, pattern, f"{location}.version.ref")
    else:
        mapping(source, "type url sha256", f"{location}.source")
        if tracking != "release" or normalized["install_type"] not in ("standard", "recipe"):
            raise ValueError(f"{location}: Release requires release tracking and a standard or recipe install")
        matching(pin, r"[0-9A-Za-z][0-9A-Za-z._+-]*", f"{location}.version.ref")
        normalized["expected_sha256"] = matching(source.get("sha256"), SHA256, f"{location}.source.sha256")
    if runtime_type in ("python-venv", "conda") and normalized["install_type"] != "recipe":
        raise ValueError(f"{location}: an isolated Python environment requires a recipe")

    if normalized["install_type"] == "recipe":
        normalized["recipe"] = f"recipes/{tool_id}/install.sh"
        recipe_path = ROOT / normalized["recipe"]
        if not recipe_path.is_file() or not recipe_path.resolve().is_relative_to((ROOT / "recipes" / tool_id).absolute()):
            raise ValueError(f"{location}: missing or out-of-tree recipe {normalized['recipe']}")
    normalized["tracking"] = tracking
    return normalized


def load_registry(path=CONFIG, target="core"):
    config = mapping(
        yaml.safe_load(path.read_text(encoding="utf-8")),
        "schema_version environment tools external_runtimes", str(path),
    )
    if type(config.get("schema_version")) is not int or config["schema_version"] != 3:
        raise ValueError(f"{path}: expected schema_version: 3")
    if target != "core":
        raise ValueError(f"targets: unknown target {target!r}; Core is the only build target")
    environment = mapping(config.get("environment"), "platform image conda packages", "environment")
    matching(environment.get("platform"), re.escape(PLATFORM), "environment.platform")
    image = matching(environment.get("image"), IMAGE_REF, "environment.image")
    packages = environment.get("packages", [])
    if not isinstance(packages, list):
        raise ValueError("environment.packages: expected a list of APT package names")
    environment_packages = {matching(package, APT_PACKAGE, "environment.packages") for package in packages}
    installer = None
    if "conda" in environment:
        installer = mapping(environment["conda"], "version url sha256", "environment.conda")
        matching(installer.get("version"), r"[0-9]+(?:\.[0-9]+){2}-[0-9]+", "environment.conda.version")
        https_url(installer.get("url"), "environment.conda.url")
        matching(installer.get("sha256"), SHA256, "environment.conda.sha256")

    external = mapping(config.get("external_runtimes", {}), "legacy", "external_runtimes")
    legacy = {"status": "not_configured", "tools": []}
    if "legacy" in external:
        provider = mapping(external["legacy"], "platform digest", "external_runtimes.legacy")
        legacy.update(
            status="configured",
            platform=matching(provider.get("platform"), r"linux/[a-z0-9]+", "Legacy platform"),
            digest=matching(provider.get("digest"), f"sha256:{SHA256}", "Legacy digest"),
        )

    if not isinstance(config.get("tools"), list):
        raise ValueError("tools: expected a list")
    selected = []
    seen_ids = set()
    for index, raw in enumerate(config["tools"]):
        location = f"tools[{index}]"
        tool = mapping(
            raw, "id name category description enabled lifecycle source version install runtime verify update",
            location,
        )
        tool_id = matching(tool.get("id"), r"[a-z0-9][a-z0-9-]*", f"{location}.id")
        if tool_id in seen_ids:
            raise ValueError(f"{location}.id: duplicate tool {tool_id}")
        seen_ids.add(tool_id)
        lifecycle = tool.get("lifecycle", "active")
        enabled = tool.get("enabled", True)
        if type(enabled) is not bool or not isinstance(lifecycle, str) or lifecycle not in LIFECYCLES:
            raise ValueError(f"{location}: invalid enabled or lifecycle")
        if not enabled or lifecycle == "archived":
            continue
        runtime = mapping(tool.get("runtime"), "type entrypoint python ref", f"{location}.runtime")
        if runtime.get("type") == "external":
            mapping(runtime, "type ref", f"{location}.runtime")
            matching(runtime.get("ref"), "legacy", f"{location}.runtime.ref")
            legacy["tools"].append(tool_id)
        elif lifecycle == "active":
            selected.append(normalize_tool(tool, tool_id, lifecycle, location))
    if installer is None:
        for tool in selected:
            if tool["runtime_type"] == "conda":
                raise ValueError(f"{tool['tool_id']}: conda runtime requires environment.conda")
    staged_commands = [tool["entrypoint"][0] for tool in selected if tool["source_type"] != "apt"]
    if len(staged_commands) != len(set(staged_commands)):
        raise ValueError("Selected custom installations and venv launchers must have distinct entrypoints")
    legacy["tools"].sort()
    return Registry(
        image, sorted(selected, key=lambda tool: tool["tool_id"]), {"legacy": legacy}, installer,
        tuple(sorted(environment_packages)),
    )


def build_files():
    """List build inputs by directory so a new Docker or manager file cannot be forgotten."""
    files = {"Dockerfile"}
    for name in BUILD_DIRECTORIES:
        for path in (ROOT / name).rglob("*"):
            if path.is_file() and path.suffix != ".pyc" and "__pycache__" not in path.parts:
                files.add(path.relative_to(ROOT).as_posix())
    return files


def recipe_files(registry):
    """Include every file of a recipe directory so bundled dependencies are covered."""
    files = set()
    for tool in registry.tools:
        folder = ROOT / "recipes" / tool["tool_id"]
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                files.add(path.relative_to(ROOT).as_posix())
    return files


def input_digest(registry):
    files = sorted(build_files() | recipe_files(registry))
    inputs = {
        "registry": registry._asdict(),
        "files": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in files},
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode("utf-8")).hexdigest()
