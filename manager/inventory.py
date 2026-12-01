#!/usr/bin/python3
"""Read tool inventories and recheck installed entrypoints and package versions."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unicodedata


IMAGE_INVENTORY = Path("/opt/kali-pentest/inventory/tools.json")
DICTIONARY_DIRS = (Path("/usr/share/seclists"), Path("/usr/share/wordlists"))
DICTIONARY_PATHS = {
    "directory": "/usr/share/seclists/Discovery/Web-Content/raft-medium-directories.txt",
    "common": "/usr/share/seclists/Discovery/Web-Content/directory-list-2.3-medium.txt",
    "users": "/usr/share/seclists/Usernames/top-usernames-shortlist.txt",
}


def dictionary_state():
    """Report dictionary availability and the commands users run to fetch them by hand."""
    installed = [str(path) for path in DICTIONARY_DIRS if path.is_dir() and any(path.iterdir())]
    return {
        "kind": "dictionary-check", "schema_version": 1, "installed": installed,
        "install": "sudo apt-get update && sudo apt-get install -y seclists",
        "clone": "git clone --depth 1 https://github.com/danielmiessler/SecLists /workspace/seclists",
        "paths": DICTIONARY_PATHS,
        "usage": f"ffuf -w {DICTIONARY_PATHS['directory']}:FUZZ -u http://target/FUZZ",
    }


def show_dictionaries(state):
    print_columns([
        ("Dictionaries", ", ".join(state["installed"]) or "not installed"),
        ("Install", state["install"]),
        ("Or clone", state["clone"]),
        ("Usage", state["usage"]),
    ])
    print()
    print_columns(sorted(state["paths"].items()))


DEFAULT_OVERRIDES = Path(".config/ktools/overrides.json")
OVERRIDABLE = ("name", "description")


def overrides_path():
    configured = os.environ.get("KTOOLS_OVERRIDES")
    return Path(configured) if configured else Path.home() / DEFAULT_OVERRIDES


def load_overrides(path):
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tools"), dict):
        raise ValueError(f"{path}: expected a tools mapping")
    overrides = {}
    for tool_id, fields in data["tools"].items():
        if not isinstance(fields, dict) or fields.keys() - set(OVERRIDABLE):
            raise ValueError(f"{path}: {tool_id}: only {', '.join(OVERRIDABLE)} can be overridden")
        overrides[tool_id] = {key: " ".join(str(value).split()) for key, value in fields.items()}
    return overrides


def save_overrides(path, overrides):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps({"tools": overrides}, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    temporary.replace(path)


def apply_overrides(tools, overrides):
    for tool in tools:
        for key, value in overrides.get(tool["tool_id"], {}).items():
            if value:
                tool[key] = value
            else:
                tool.pop(key, None)
    return tools


def description_base(tools):
    return {tool["tool_id"]: " ".join(str(tool.get("description") or "").split()) for tool in tools}


def record_description(overrides, base, tool_id, text):
    if tool_id not in base:
        raise ValueError(f"unknown tool ID: {tool_id}")
    if text == base[tool_id]:
        overrides.pop(tool_id, None)
        return
    overrides[tool_id] = {**overrides.get(tool_id, {}), "description": text}


def read_description_rows(path):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        tool_id, _, text = line.partition("\t")
        rows.append((tool_id.strip(), " ".join(text.split())))
    return rows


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
    if runtime_type in ("python-venv", "conda"):
        environment = Path(runtime["environment"])
        interpreter = environment / "bin/python"
        marker = (
            (environment / "pyvenv.cfg").is_file() if runtime_type == "python-venv"
            else (environment / "conda-meta").is_dir()
        )
        if not marker or not os.access(interpreter, os.X_OK):
            errors.append(f"{runtime_type} environment missing or incomplete")

    source = tool["source"]
    expected = dict(runtime.get("packages", {}))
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


def terminal_width(text):
    return sum(
        2 if unicodedata.east_asian_width(character) in ("W", "F") else 1
        for character in text if not unicodedata.combining(character)
    )


def print_columns(rows):
    widths = [max(map(terminal_width, column)) for column in zip(*rows)]
    for row in rows:
        padded = [text + " " * (width - terminal_width(text)) for text, width in zip(row, widths)]
        print("  ".join(padded).rstrip())


def print_table(headers, rows):
    separators = tuple("-" * terminal_width(heading) for heading in headers)
    print_columns([headers, separators, *rows])


def show_tools(tools, human):
    rows = [(tool["tool_id"], tool["version"], tool.get("category") or "—") for tool in tools]
    if human:
        if rows:
            print_table(("TOOL", "VERSION", "CATEGORY"), rows)
        else:
            print("No matching tools.")
    else:
        for row in rows:
            print("\t".join(row))


def show_tool_info(tool):
    runtime = tool.get("runtime", {})
    source = tool["source"]
    build_check = tool.get("verification") or tool.get("verification_status", "")
    fields = [
        ("Tool", tool["tool_id"]),
        ("Name", tool.get("name") if tool.get("name") != tool["tool_id"] else None),
        ("Version", tool["version"]),
        ("Category", tool.get("category")),
        ("Entry point", shlex.join(tool.get("entrypoint") or runtime["entrypoint"])),
        ("Source", " / ".join(filter(None, (source["type"], source.get("package"))))),
        ("Build check", build_check.replace("_", " ").capitalize()),
        ("Environment", runtime.get("environment")),
        ("Description", tool.get("description")),
    ]
    print_columns([(label, " ".join(str(value).split())) for label, value in fields if value])


def show_external_info(name, runtime):
    fields = [("Runtime", name), ("Status", runtime["status"].replace("_", " ").capitalize())]
    for label, key in (("Platform", "platform"), ("Digest", "digest")):
        if runtime.get(key):
            fields.append((label, runtime[key]))
    if runtime.get("tools"):
        fields.append(("Tools", ", ".join(runtime["tools"])))
    print_columns(fields)


def show_checks(checks):
    rows = [(check["tool_id"], check["status"].capitalize()) for check in checks]
    if rows:
        print_table(("TOOL", "STATUS"), rows)
    else:
        print("No tools to check.")
    failures = [(check["tool_id"], error) for check in checks for error in check.get("errors", [])]
    if failures:
        print()
        print_columns(failures)


def run_describe(args, tools, overrides, base):
    path = overrides_path()
    if args.list:
        for tool in tools:
            print(f"{tool['tool_id']}\t{' '.join(str(tool.get('description') or '').split())}")
        return 0
    if args.import_file:
        for tool_id, text in read_description_rows(args.import_file):
            record_description(overrides, base, tool_id, text)
    elif args.tool_id is not None and args.clear:
        overrides.pop(args.tool_id, None)
    elif args.tool_id is not None and args.text is not None:
        record_description(overrides, base, args.tool_id, " ".join(args.text.split()))
    else:
        raise ValueError("describe requires --list, --import-file, <tool_id> <text> or <tool_id> --clear")
    save_overrides(path, overrides)
    print(path)
    return 0


def main():
    parser = argparse.ArgumentParser(prog="ktools", description=__doc__)
    parser.add_argument("--manifest", type=Path, default=IMAGE_INVENTORY)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="list installed tools")
    listing.add_argument("--category", help="show only tools in this category")
    listing.add_argument("--format", choices=("table", "tsv"))
    info = commands.add_parser("info", help="show details for a tool or external runtime")
    info.add_argument("--external", action="store_true", help="query an external runtime")
    info.add_argument("--format", choices=("text", "json"))
    info.add_argument("tool_id")
    search = commands.add_parser("search", help="find tools by ID, name, category or description")
    search.add_argument("term")
    search.add_argument("--format", choices=("table", "tsv"))
    commands.add_parser("version", help="print the installed version").add_argument("tool_id")
    commands.add_parser("export", help="export the complete inventory").add_argument(
        "--json", required=True, action="store_true",
    )
    dictionaries = commands.add_parser("dictionaries", help="report dictionaries and how to install them")
    dictionaries.add_argument("--format", choices=("text", "json"))
    verify = commands.add_parser("verify", help="recheck installed tools")
    verify.add_argument("tool_id", nargs="?")
    verify.add_argument("--format", choices=("table", "json"))
    docs = commands.add_parser("docs", help="generate the Markdown tool overview")
    docs.add_argument("--inventory-root", type=Path, default=Path("inventory"))
    docs.add_argument("--output", type=Path, default=Path("docs/TOOLS.md"))
    describe = commands.add_parser("describe", help="list or adjust tool descriptions without rebuilding")
    describe.add_argument("tool_id", nargs="?")
    describe.add_argument("text", nargs="?")
    describe.add_argument("--list", action="store_true", help="print ID and description as TSV")
    describe.add_argument("--import-file", type=Path, help="apply a TSV exported with --list")
    describe.add_argument("--clear", action="store_true", help="drop the local override of a tool")
    args = parser.parse_args()
    try:
        if args.command == "docs":
            content = render_docs(select_inventories(args.inventory_root))
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(content, encoding="utf-8")
            print(args.output)
            return 0
        if args.command == "dictionaries":
            state = dictionary_state()
            human = sys.stdout.isatty() if args.format is None else args.format == "text"
            if human:
                show_dictionaries(state)
            else:
                print_json(state)
            return 0

        manifest = read_manifest(args.manifest)
        output_format = getattr(args, "format", None)
        human = sys.stdout.isatty() if output_format is None else output_format in ("table", "text")
        if args.command == "info" and args.external:
            externals = manifest.get("external_runtimes", {})
            if args.tool_id not in externals:
                raise ValueError(f"unknown external runtime: {args.tool_id}")
            if human:
                show_external_info(args.tool_id, externals[args.tool_id])
            else:
                print_json(externals[args.tool_id])
            return 0
        tools = sorted(manifest["tools"], key=lambda tool: tool["tool_id"])
        base = description_base(tools)
        overrides = load_overrides(overrides_path())
        apply_overrides(tools, overrides)
        tool_id = getattr(args, "tool_id", None)
        if tool_id is not None:
            tools = [tool for tool in tools if tool["tool_id"] == tool_id]
            if not tools:
                raise ValueError(f"unknown tool ID: {tool_id}")
        if args.command == "describe":
            return run_describe(args, tools, overrides, base)
        if args.command == "export":
            print_json(manifest)
        elif args.command == "info":
            if human:
                show_tool_info(tools[0])
            else:
                print_json(tools[0])
        elif args.command == "version":
            print(tools[0]["version"])
        elif args.command == "verify":
            checks = [verify_tool(tool) for tool in tools]
            if human:
                show_checks(checks)
            else:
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
            show_tools(tools, human)
        return 0
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"ktools: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
