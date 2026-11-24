"""Publish verified local images as an immutable release set and replay them."""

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
from .inventory import read_manifest, render_docs
from .registry import PLATFORM, ROOT, SHA256, load_registry, matching


VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
TARGET = r"[a-z0-9][a-z0-9-]*"


def file_sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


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
    approved, _ = build.lock_paths(target)
    base, tools = load_registry(target=target)
    expected = build.validated_lock(approved, base, tools, target)
    paths = (ROOT / "inventory").glob(f"*/{target}/{PLATFORM.replace('/', '-')}/build.json")
    for path in sorted(paths, key=lambda entry: entry.stat().st_mtime_ns, reverse=True):
        record = json.loads(path.read_text())
        if (
            record.get("image_id") == image_id and record.get("target") == target
            and record.get("platform") == PLATFORM and record.get("lock") == expected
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
    new = {"version": version, "record_sha256": file_sha256(path)}
    stable = root / "stable.json"
    with serialize(root):
        if stable_token(root) != expected:
            if stable.exists() and json.loads(stable.read_text()) == new:
                return
            raise ValueError("stable release changed during verification; retry")
        build.write_lock(stable, new)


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
    for name in ("tools.json", "packages.tsv", "build.json"):
        shutil.copyfile(files / name, directory / name)
    build.write_lock(directory / "verification.json", verified)
    return {
        "target": target, "platform": PLATFORM, "image_id": record["image_id"],
        "image": image, "manifest_digest": digest,
        "archive_sha256": file_sha256(archive),
        "base_image": record["lock"]["base_image"], "build_id": record["build_id"],
        "evidence": {name: file_sha256(directory / name) for name in (
            "tools.json", "packages.tsv", "build.json", "verification.json",
        )},
    }


def restore(root, version, activate_stable):
    before = stable_token(root)
    directory = root / version
    record = json.loads((directory / "release.json").read_text())
    if record.get("schema_version") != 1 or record["version"] != version:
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


def publish(root, version, targets, build_version=None):
    before = stable_token(root)
    with serialize(root):
        target_dir = root / version
        if target_dir.exists():
            raise ValueError(f"{version}: release already exists; use rollback or select a new version")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip():
        raise ValueError("publish requires a clean repository with reviewed locks committed")
    with tempfile.TemporaryDirectory(prefix=f".{version}-", dir=root) as temporary:
        staged = Path(temporary) / version
        staged.mkdir()
        records = [export_target(staged / target, build_version or version, target) for target in targets]
        manifests = [read_manifest(staged / target / "tools.json") for target in targets]
        (staged / "TOOLS.md").write_text(render_docs(manifests), encoding="utf-8")
        build.write_lock(staged / "release.json", {
            "schema_version": 1, "version": version, "git_commit": commit, "targets": records,
        })
        with serialize(root):
            if target_dir.exists():
                raise ValueError(f"{version}: another process published this release")
            staged.rename(target_dir)
    activate(root, version, before)
    print(target_dir / "release.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("publish", "replay", "rollback"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--root", default=ROOT / "releases", type=Path)
    parser.add_argument("--targets", default="core venv-demo legacy")
    parser.add_argument("--build-version")
    args = parser.parse_args()
    try:
        version = matching(args.version, VERSION, "release version")
        if args.action == "publish":
            targets = [matching(target, TARGET, "release target") for target in args.targets.split()]
            if not targets or len(set(targets)) != len(targets):
                raise ValueError("release targets must be nonempty and unique")
            build_version = matching(args.build_version, VERSION, "build version") if args.build_version else None
            publish(args.root.resolve(), version, targets, build_version)
        else:
            restore(args.root.resolve(), version, args.action == "rollback")
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"release: {error}\n")


if __name__ == "__main__":
    main()
