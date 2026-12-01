"""Publish verified Core releases and replay archived images."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from . import build
from .inventory import file_sha256, read_manifest, render_docs
from .registry import PLATFORM, ROOT, SHA256, input_digest, load_registry, matching


VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
TARGET = r"[a-z0-9][a-z0-9-]*"


def archive_manifest(path, image_id):
    """Identify the OCI platform manifest for the saved image config ID."""
    with tarfile.open(path, "r:*") as archive:
        def entry(name):
            with archive.extractfile(name) as file:
                return file.read()

        def descriptor(item):
            digest = matching(item.get("digest"), f"sha256:{SHA256}", "OCI descriptor")
            contents = entry(f"blobs/sha256/{digest.removeprefix('sha256:')}")
            if f"sha256:{hashlib.sha256(contents).hexdigest()}" != digest:
                raise ValueError(f"{path}: OCI descriptor digest mismatch")
            return digest, json.loads(contents)

        queue = [(item, False) for item in json.loads(entry("index.json"))["manifests"]]
        while queue:
            item, parent_matches = queue.pop()
            digest, manifest = descriptor(item)
            matches = parent_matches or digest == image_id
            if "manifests" in manifest:
                queue.extend((child, matches) for child in manifest["manifests"])
            elif matches or manifest.get("config", {}).get("digest") == image_id:
                _, config = descriptor(manifest["config"])
                actual_platform = f"{config.get('os')}/{config.get('architecture')}"
                if actual_platform == PLATFORM:
                    return digest
    raise ValueError(f"{path}: OCI manifest for {image_id} ({PLATFORM}) is missing")


def matching_build(target, image):
    image_id = build.docker("image", "inspect", "--format", "{{.Id}}", image, capture=True).strip()
    matching(image_id, f"sha256:{SHA256}", "image ID")
    registry = build.apply_python_env(load_registry(target=target), build.python_env())
    expected_lock = build.lock_digest(build.validated_lock(build.LOCK, registry.tools, registry.conda_installer))
    expected_environment = build.lock_digest(build.validated_environment(build.ENVIRONMENT_LOCK, registry))
    expected_inputs = input_digest(registry)
    paths = (ROOT / "inventory").glob(f"*/{target}/{PLATFORM.replace('/', '-')}/build.json")
    for path in sorted(paths, key=lambda entry: entry.stat().st_mtime_ns, reverse=True):
        record = json.loads(path.read_text())
        if (
            (record.get("kind"), record.get("schema_version")) == ("build-record", 2)
            and record.get("image_id") == image_id and record.get("image") == image
            and record.get("tool_lock_sha256") == expected_lock
            and record.get("environment_lock_sha256") == expected_environment
            and record.get("build_inputs_sha256") == expected_inputs
            and record.get("verification") == "passed"
        ):
            return path.parent, record
    raise ValueError(f"{image}: no passing build that matches the currently approved lock")


def verify_image(image_id):
    data = build.run_candidate(
        image_id, "-eu", "-c", 'test "$(id -u)" -ne 0; ktools verify', capture=True,
    )
    return json.loads(data)


@contextmanager
def serialize(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def stable_token(root):
    path = root / "stable.json"
    return path.read_bytes() if path.is_file() else None


def activate(root, version, expected):
    path = root / version / "release.json"
    new = {"kind": "stable-release", "schema_version": 2, "version": version, "record_sha256": file_sha256(path)}
    stable = root / "stable.json"
    with serialize(root):
        if stable_token(root) != expected:
            if stable.exists() and json.loads(stable.read_text()) == new:
                return
            raise ValueError("stable release changed during verification; retry")
        build.write_json(stable, new)


def export_target(directory, version, target):
    image = f"kali-tool-images:{target}-{version}"
    files, record = matching_build(target, image)
    verified = verify_image(record["image_id"])
    live_inventory = json.loads(build.run_candidate(
        record["image_id"], "-ec", "ktools export --json", capture=True,
    ))
    if live_inventory != read_manifest(files / "tools.json") or verified["target"] != target:
        raise ValueError(f"{image}: recheck and inventory do not match the selected target")
    directory.mkdir()
    archive = directory / "image.tar"
    build.docker("image", "save", "--output", str(archive), record["image_id"])
    digest = archive_manifest(archive, record["image_id"])
    evidence = ("tools.json", "build.json")
    for name in evidence:
        shutil.copyfile(files / name, directory / name)
    return {
        "target": target, "platform": PLATFORM, "image_id": record["image_id"],
        "image": image, "manifest_digest": digest,
        "archive_sha256": file_sha256(archive),
        "evidence": {name: file_sha256(directory / name) for name in evidence},
    }


def restore(root, version, activate_stable):
    before = stable_token(root)
    directory = root / version
    record = json.loads((directory / "release.json").read_text())
    if (record.get("schema_version") != 1 and (record.get("schema_version"), record.get("kind")) != (2, "release-record")) or record["version"] != version:
        raise ValueError("release format or version differs from its archive directory")
    names = [matching(item["target"], TARGET, "release target") for item in record["targets"]]
    if not names or len(set(names)) != len(names):
        raise ValueError("release targets must be nonempty and unique")
    for target in record["targets"]:
        name = matching(target["target"], TARGET, "release target")
        archive = directory / name / "image.tar"
        for file, digest in target["evidence"].items():
            matching(file, r"[a-z][a-z0-9.-]*", "evidence file")
            if file_sha256(directory / name / file) != digest:
                raise ValueError(f"{name}: release evidence changed ({file})")
        if file_sha256(archive) != target["archive_sha256"]:
            raise ValueError(f"{name}: release archive SHA-256 mismatch")
        if archive_manifest(archive, target["image_id"]) != target["manifest_digest"]:
            raise ValueError(f"{name}: platform manifest digest mismatch")
    for target in record["targets"]:
        name = target["target"]
        build.docker("image", "load", "--input", str(directory / name / "image.tar"))
        verified = verify_image(target["image_id"])
        if verified["target"] != name or verified["platform"] != target["platform"]:
            raise ValueError(f"{name}: restored image does not match the release")
    if activate_stable:
        activate(root, version, before)
    print(f"{version}: verified {len(record['targets'])} archived images")


def publish(root, version, build_version=None):
    image_tag = f"kali-tool-images:core-{build_version or version}"
    with serialize(root):
        before = stable_token(root)
        target_dir = root / version
        record_path = target_dir / "release.json"
        if target_dir.exists():
            stable = json.loads(before) if before else {}
            if record_path.is_file() and stable.get("version") == version and stable.get("record_sha256") == file_sha256(record_path):
                record = json.loads(record_path.read_text())
                if [target.get("image") for target in record["targets"]] == [image_tag]:
                    print(record_path)
                    return
            raise ValueError(f"{version}: release already exists; use rollback or select a new version")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip():
        raise ValueError("publish requires a clean repository with reviewed locks committed")
    with tempfile.TemporaryDirectory(prefix=f".{version}-", dir=root) as temporary:
        staged = Path(temporary) / version
        staged.mkdir()
        record = export_target(staged / "core", build_version or version, "core")
        manifest = read_manifest(staged / "core" / "tools.json")
        (staged / "TOOLS.md").write_text(render_docs([manifest]), encoding="utf-8")
        build.write_json(staged / "release.json", {
            "kind": "release-record", "schema_version": 2, "version": version, "git_commit": commit, "targets": [record],
        })
        with serialize(root):
            if target_dir.exists():
                raise ValueError(f"{version}: another process published this release")
            staged.rename(target_dir)
    activate(root, version, before)
    print(record_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("publish", "replay", "rollback"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--root", default=ROOT / "releases", type=Path)
    parser.add_argument("--build-version")
    args = parser.parse_args()
    try:
        version = matching(args.version, VERSION, "release version")
        if args.action == "publish":
            build_version = matching(args.build_version, VERSION, "build version") if args.build_version else None
            publish(args.root.resolve(), version, build_version)
        else:
            restore(args.root.resolve(), version, args.action == "rollback")
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"release: {error}\n")


if __name__ == "__main__":
    main()
