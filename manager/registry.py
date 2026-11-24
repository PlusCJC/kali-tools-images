"""Normalize the single-platform registry used by Core."""

import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/tools.yaml"
PLATFORM = "linux/amd64"
BUILD_FILES = (
    "Dockerfile", "docker/install-core.sh", "docker/install-recipes.sh",
    "manager/registry.py", "manager/build.py", "manager/sources.py", "manager/inventory.py",
)
IMAGE_REF = r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*(?:@sha256:[0-9a-f]{64})?"
VERSION = r"[0-9][a-zA-Z0-9.+:~\-]*"
SHA256 = r"[0-9a-f]{64}"
GIT_COMMIT = r"[0-9a-f]{40}"
LIFECYCLES = {"active", "experimental", "legacy", "deprecated", "archived"}


def mapping(value, fields, location):
    if not isinstance(value, dict) or value.keys() - set(fields.split()):
        raise ValueError(f"{location}: expected a mapping with fields {fields}")
    return value


def matching(value, pattern, location):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"{location}: invalid value {value!r}")
    return value


def strings(value, location):
    if not isinstance(value, list) or not value or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{location}: expected a nonempty list of strings")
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


def normalize_tool(tool, tool_id, lifecycle, location, *, target_kind="standard"):
    source = mapping(tool.get("source"), "type package url sha256", f"{location}.source")
    version = mapping(tool.get("version", {}), "tracking ref", f"{location}.version")
    install = mapping(tool.get("install", {}), "type", f"{location}.install")
    runtime = mapping(tool.get("runtime"), "type entrypoint python", f"{location}.runtime")
    update = mapping(tool.get("update", {}), "policy", f"{location}.update")
    runtime_type = runtime.get("type", "native")
    if runtime_type not in ("native", "python-venv", "container"):
        raise ValueError(f"{location}.runtime.type: expected native, python-venv or container")
    if runtime_type == "container" and target_kind != "legacy":
        raise ValueError(f"{location}: container runtime requires a legacy target")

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
    if runtime_type == "python-venv":
        python = matching(runtime.get("python"), r"3(?:\.[0-9]+)?", f"{location}.runtime.python")
        interpreter = f"python{python}"
        normalized.update(python=python, runtime_packages=[interpreter, f"{interpreter}-venv"])
        matching(entrypoint[0], r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", f"{location}.runtime.entrypoint")
    elif "python" in runtime:
        raise ValueError(f"{location}.runtime.python: only applies to python-venv")

    if normalized["source_type"] == "apt":
        mapping(source, "type package", f"{location}.source")
        if version.get("tracking", "package") != "package" or normalized["install_type"] != "standard":
            raise ValueError(f"{location}: APT requires package tracking and standard installation")
        if pin is not None:
            matching(pin, VERSION, f"{location}.version.ref")
        normalized["package"] = matching(source.get("package", tool_id), r"[a-z0-9][a-z0-9+.-]+", location)
        if runtime_type == "python-venv" and normalized["package"] != normalized["runtime_packages"][0]:
            raise ValueError(f"{location}: use the interpreter APT package for a venv launcher")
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
    if runtime_type == "python-venv" and normalized["install_type"] != "recipe":
        raise ValueError(f"{location}: a Python source or Release artifact requires a recipe")

    if normalized["install_type"] == "recipe":
        normalized["recipe"] = f"recipes/{tool_id}/install.sh"
        recipe_path = ROOT / normalized["recipe"]
        if not recipe_path.is_file() or not recipe_path.resolve().is_relative_to((ROOT / "recipes" / tool_id).absolute()):
            raise ValueError(f"{location}: missing or out-of-tree recipe {normalized['recipe']}")
    normalized["tracking"] = tracking
    return normalized


def load_registry(path=CONFIG, target="core"):
    config = mapping(yaml.safe_load(path.read_text(encoding="utf-8")), "schema_version base targets tools assets", str(path))
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError(f"{path}: expected schema_version: 1")
    if config.get("assets"):
        raise ValueError(f"{path}: external assets are not supported in v0.3.0")

    base = mapping(config.get("base"), "image", "base")
    default_image = matching(base.get("image"), IMAGE_REF, "base.image")
    targets = config.get("targets")
    if not isinstance(targets, dict) or target not in targets:
        raise ValueError(f"targets: unknown target {target!r}")
    known_profiles = set()
    for target_id, raw in targets.items():
        matching(target_id, r"[a-z0-9][a-z0-9-]*", "target ID")
        entry = mapping(raw, "kind base platforms profiles lifecycles", f"targets.{target_id}")
        known_profiles.update(strings(entry.get("profiles"), f"targets.{target_id}.profiles"))
    selected_target = targets[target]
    location = f"targets.{target}"
    if selected_target.get("platforms") != [PLATFORM]:
        raise ValueError(f"{location}.platforms: expected [{PLATFORM}]")
    profiles = set(selected_target["profiles"])
    lifecycles = set(strings(selected_target.get("lifecycles"), f"{location}.lifecycles"))
    kind = selected_target.get("kind", "standard")
    if lifecycles - LIFECYCLES or kind not in ("standard", "legacy"):
        raise ValueError(f"{location}: invalid target kind or lifecycle")
    if "legacy" in lifecycles and kind != "legacy":
        raise ValueError(f"{location}: tools with a legacy lifecycle require a legacy target")
    target_base = mapping(selected_target.get("base", {}), "image", f"{location}.base")
    image = matching(target_base.get("image", default_image), IMAGE_REF, f"{location}.base.image")

    if not isinstance(config.get("tools"), list):
        raise ValueError("tools: expected a list")
    selected = []
    seen_ids = set()
    for index, raw in enumerate(config["tools"]):
        location = f"tools[{index}]"
        tool = mapping(
            raw, "id name category description enabled lifecycle source version install runtime verify update profiles",
            location,
        )
        tool_id = matching(tool.get("id"), r"[a-z0-9][a-z0-9-]*", f"{location}.id")
        if tool_id in seen_ids:
            raise ValueError(f"{location}.id: duplicate tool {tool_id}")
        seen_ids.add(tool_id)
        groups = set(strings(tool.get("profiles"), f"{location}.profiles"))
        if groups - known_profiles:
            raise ValueError(f"{location}.profiles: unknown profiles {', '.join(sorted(groups - known_profiles))}")
        lifecycle = tool.get("lifecycle", "active")
        enabled = tool.get("enabled", True)
        if type(enabled) is not bool or not isinstance(lifecycle, str) or lifecycle not in LIFECYCLES:
            raise ValueError(f"{location}: invalid enabled or lifecycle")
        if enabled and groups & profiles and lifecycle in lifecycles and lifecycle != "archived":
            selected.append(normalize_tool(tool, tool_id, lifecycle, location, target_kind=kind))
    staged_commands = [
        tool["entrypoint"][0] for tool in selected
        if tool["source_type"] != "apt" or tool["runtime_type"] == "python-venv"
    ]
    if len(staged_commands) != len(set(staged_commands)):
        raise ValueError("Selected custom installations and venv launchers must have distinct entrypoints")
    return image, sorted(selected, key=lambda tool: tool["tool_id"])


def input_digest(image, tools, target="core"):
    files = sorted(set(BUILD_FILES) | {tool["recipe"] for tool in tools if "recipe" in tool})
    inputs = {
        "base": image,
        "target": target,
        "platform": PLATFORM,
        "tools": [
            {key: value for key, value in tool.items() if key not in {"name", "category", "description", "lifecycle"}}
            for tool in tools
        ],
        "files": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in files},
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode("utf-8")).hexdigest()
