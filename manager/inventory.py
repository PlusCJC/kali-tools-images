#!/usr/bin/python3
"""Read tool inventories and recheck installed entrypoints and package versions."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


IMAGE_INVENTORY = Path("/opt/kali-pentest/inventory/tools.json")


def file_sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def read_manifest(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or (data.get("schema_version") != 1 and (data.get("schema_version"), data.get("kind")) != (2, "tool-inventory"))
        or not all(isinstance(data.get(key), str) and data[key] for key in ("platform", "target"))
        or not isinstance(data.get("tools"), list)
    ):
        raise ValueError(f"{path}: invalid tool inventory")
    ids = set()
    for tool in data["tools"]:
        if not isinstance(tool, dict) or not isinstance(tool.get("tool_id"), str) or tool["tool_id"] in ids:
            raise ValueError(f"{path}: invalid or duplicate tool ID")
        ids.add(tool["tool_id"])
    return data


def verify_tool(tool):
    runtime = tool.get("runtime", {})
    runtime_type = runtime.get("type")
    entrypoint = shutil.which((tool.get("entrypoint") or runtime["entrypoint"])[0])
    errors = []
    if not entrypoint or not Path(entrypoint).is_file():
        errors.append("entrypoint missing or not executable")
    if runtime_type == "python-venv":
        environment = Path(runtime["environment"])
        interpreter = environment / "bin/python"
        if not (environment / "pyvenv.cfg").is_file() or not os.access(interpreter, os.X_OK):
            errors.append("Python virtual environment missing or incomplete")

    source = tool["source"]
    expected = dict(runtime.get("packages", {})) if runtime_type != "conda" else {}
    if source["type"] == "apt":
        package = source["package"]
        if "architecture" in tool:
            package = f"{package}:{tool['architecture']}"
        expected[package] = tool["version"]
    for package, version in sorted(expected.items()):
        result = subprocess.run(
            ["dpkg-query", "-W", "-f=${Version}\t${db:Status-Status}", "--", package],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if result.returncode or result.stdout != f"{version}\tinstalled":
            errors.append(f"package {package} version or installation status differs")
    if runtime_type == "conda":
        environment = Path(runtime["environment"])
        if not os.access(environment / "bin/python", os.X_OK):
            errors.append("Conda environment interpreter is missing")
        actual = {
            item["name"]: (item["version"], item["build"])
            for path in (environment / "conda-meta").glob("*.json")
            for item in (json.loads(path.read_text(encoding="utf-8")),)
        }
        locked = {name: (item["version"], item["build"]) for name, item in runtime["packages"].items()}
        if actual.keys() != locked.keys():
            errors.append("Conda environment package set differs from the lock")
        for name, expected_build in locked.items():
            if actual.get(name) != expected_build:
                errors.append(f"Conda package {name} version or build differs from the lock")
    result = {"tool_id": tool["tool_id"], "status": "failed" if errors else "passed"}
    if errors:
        result["errors"] = errors
    return result


def select_inventories(root):
    latest = {}
    for path in root.glob("*/core/*/tools.json"):
        manifest = read_manifest(path)
        key = manifest["target"], manifest["platform"]
        if path.parent.parent.name != key[0] or path.parent.name != key[1].replace("/", "-"):
            raise ValueError(f"{path}: directory does not match inventory target and platform")
        rank = (path.stat().st_mtime_ns, path.parent.parent.parent.name)
        if key not in latest or rank > latest[key][0]:
            latest[key] = rank, manifest
    if not latest:
        raise ValueError(f"{root}: no build inventories found")
    return [latest[key][1] for key in sorted(latest)]


def markdown_cell(value):
    return " ".join(str(value).split()).replace("&", "&amp;").replace("<", "&lt;").replace(
        ">", "&gt;"
    ).replace("|", "&#124;").replace("`", "&#96;")


def render_docs(inventories):
    lines = [
        "# 工具资产总览", "",
        "| 目标 | 平台 | 工具 ID | 名称 | 分类 | 版本 | 构建期检查 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for manifest in inventories:
        for tool in sorted(manifest["tools"], key=lambda row: row["tool_id"]):
            cells = [
                manifest["target"], manifest["platform"], tool["tool_id"], tool.get("name") or tool["tool_id"],
                tool.get("category") or "—", tool["version"],
                tool.get("verification", tool.get("verification_status", "not_run")),
            ]
            lines.append("| " + " | ".join(map(markdown_cell, cells)) + " |")
    return "\n".join(lines) + "\n"


def print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(prog="ktools", description=__doc__)
    parser.add_argument("--manifest", type=Path, default=IMAGE_INVENTORY)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list").add_argument("--category")
    info = commands.add_parser("info")
    info.add_argument("--external", action="store_true")
    info.add_argument("tool_id")
    commands.add_parser("search").add_argument("term")
    commands.add_parser("version").add_argument("tool_id")
    commands.add_parser("export").add_argument("--json", required=True, action="store_true")
    commands.add_parser("verify").add_argument("tool_id", nargs="?")
    docs = commands.add_parser("docs")
    docs.add_argument("--inventory-root", type=Path, default=Path("inventory"))
    docs.add_argument("--output", type=Path, default=Path("docs/TOOLS.md"))
    args = parser.parse_args()
    try:
        if args.command == "docs":
            content = render_docs(select_inventories(args.inventory_root))
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(content, encoding="utf-8")
            print(args.output)
            return 0

        manifest = read_manifest(args.manifest)
        if args.command == "info" and args.external:
            externals = manifest.get("external_runtimes", {})
            if args.tool_id not in externals:
                raise ValueError(f"unknown external runtime: {args.tool_id}")
            print_json(externals[args.tool_id])
            return 0
        tools = sorted(manifest["tools"], key=lambda tool: tool["tool_id"])
        tool_id = getattr(args, "tool_id", None)
        if tool_id is not None:
            tools = [tool for tool in tools if tool["tool_id"] == tool_id]
            if not tools:
                raise ValueError(f"unknown tool ID: {tool_id}")
        if args.command == "export":
            print_json(manifest)
        elif args.command == "info":
            print_json(tools[0])
        elif args.command == "version":
            print(tools[0]["version"])
        elif args.command == "verify":
            checks = [verify_tool(tool) for tool in tools]
            print_json({
                "kind": "tool-check", "schema_version": 2, "target": manifest["target"],
                "platform": manifest["platform"], "checks": checks,
            })
            return int(any(check["status"] == "failed" for check in checks))
        else:
            if args.command == "search":
                term = args.term.casefold()
                fields = ("tool_id", "name", "category", "description")
                tools = [tool for tool in tools if any(term in str(tool.get(k) or "").casefold() for k in fields)]
            elif args.category:
                tools = [tool for tool in tools if tool.get("category") == args.category]
            for tool in tools:
                print(f"{tool['tool_id']}\t{tool['version']}\t{tool.get('category') or '—'}")
        return 0
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"ktools: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
