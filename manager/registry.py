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
    "manager/registry.py", "manager/build.py", "manager/sources.py",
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


def normalize_tool(tool, tool_id, lifecycle, location):
    source = mapping(tool.get("source"), "type package url sha256", f"{location}.source")
    version = mapping(tool.get("version", {}), "tracking ref", f"{location}.version")
    install = mapping(tool.get("install", {}), "type", f"{location}.install")
    runtime = mapping(tool.get("runtime"), "type entrypoint", f"{location}.runtime")
    update = mapping(tool.get("update", {}), "policy", f"{location}.update")
    if runtime.get("type", "native") != "native":
        raise ValueError(f"{location}.runtime.type: expected native")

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
        "lifecycle": lifecycle,
        "version_ref": pin,
        "update_policy": policy,
        "entrypoint": entrypoint,
        "verify": verification,
    }
    if normalized["source_type"] == "apt":
        mapping(source, "type package", f"{location}.source")
        if version.get("tracking", "package") != "package" or normalized["install_type"] != "standard":
            raise ValueError(f"{location}: APT requires package tracking and standard installation")
        if pin is not None:
            matching(pin, VERSION, f"{location}.version.ref")
        normalized["package"] = matching(source.get("package", tool_id), r"[a-z0-9][a-z0-9+.-]+", location)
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

    if normalized["install_type"] == "recipe":
        normalized["recipe"] = f"recipes/{tool_id}/install.sh"
        recipe_path = ROOT / normalized["recipe"]
        if not recipe_path.is_file() or not recipe_path.resolve().is_relative_to((ROOT / "recipes" / tool_id).absolute()):
            raise ValueError(f"{location}: missing or out-of-tree recipe {normalized['recipe']}")
    normalized["tracking"] = tracking
    return normalized


def load_registry(path=CONFIG):
    config = mapping(yaml.safe_load(path.read_text(encoding="utf-8")), "schema_version base targets tools assets", str(path))
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError(f"{path}: expected schema_version: 1")
    if config.get("assets"):
        raise ValueError(f"{path}: external assets are not supported by Core v0.2.0")

    base = mapping(config.get("base"), "image", "base")
    image = matching(base.get("image"), IMAGE_REF, "base.image")
    targets = mapping(config.get("targets"), "core", "targets")
    core = mapping(targets.get("core"), "platforms profiles lifecycles", "targets.core")
    if core.get("platforms") != [PLATFORM]:
        raise ValueError(f"targets.core.platforms: expected [{PLATFORM}]")
    profiles = set(strings(core.get("profiles"), "targets.core.profiles"))
    lifecycles = set(strings(core.get("lifecycles"), "targets.core.lifecycles"))
    if lifecycles - LIFECYCLES:
        raise ValueError("targets.core.lifecycles: unknown lifecycle")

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
        if groups - profiles:
            raise ValueError(f"{location}.profiles: unknown profiles {', '.join(sorted(groups - profiles))}")
        lifecycle = tool.get("lifecycle", "active")
        enabled = tool.get("enabled", True)
        if type(enabled) is not bool or not isinstance(lifecycle, str) or lifecycle not in LIFECYCLES:
            raise ValueError(f"{location}: invalid enabled or lifecycle")
        if enabled and lifecycle in lifecycles and lifecycle != "archived":
            selected.append(normalize_tool(tool, tool_id, lifecycle, location))
    recipe_commands = [tool["entrypoint"][0] for tool in selected if tool["source_type"] != "apt"]
    if len(recipe_commands) != len(set(recipe_commands)):
        raise ValueError("Selected Git and Release tools must have distinct entrypoints")
    return image, sorted(selected, key=lambda tool: tool["tool_id"])


def input_digest(image, tools):
    files = sorted(set(BUILD_FILES) | {tool["recipe"] for tool in tools if "recipe" in tool})
    inputs = {
        "base": image,
        "target": "core",
        "platform": PLATFORM,
        "tools": [
            {key: value for key, value in tool.items() if key not in {"name", "category", "lifecycle"}}
            for tool in tools
        ],
        "files": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in files},
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode("utf-8")).hexdigest()
