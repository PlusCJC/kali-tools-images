"""Resolve and stage reviewed Git snapshots and Release artifacts."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.request import HTTPRedirectHandler, build_opener

from .registry import GIT_COMMIT, https_url, matching


class HttpsRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        https_url(newurl, "Release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def git(*args, capture=True):
    return subprocess.run(
        ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
         "-c", "http.followRedirects=false", *args],
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
        timeout=180,
    ).stdout


def resolve_git(tool, previous, *, refresh=True):
    ref = tool["version_ref"]
    if tool["tracking"] == "commit":
        return ref
    if previous is not None and (not refresh or tool["update_policy"] != "review"):
        validate_source(tool, previous)
        return previous["commit"]

    prefix = "refs/heads" if tool["tracking"] == "branch" else "refs/tags"
    remote_ref = f"{prefix}/{ref}"
    refs = {}
    listing = git("ls-remote", "--exit-code", tool["url"], remote_ref, f"{remote_ref}^{{}}")
    for line in listing.splitlines():
        object_id, advertised_ref = line.split("\t", 1)
        refs[advertised_ref] = object_id
    return matching(refs.get(f"{remote_ref}^{{}}", refs.get(remote_ref)), GIT_COMMIT, remote_ref)


def git_archive(url, commit, output):
    with tempfile.TemporaryDirectory(prefix="locked-git-") as repo:
        git("-C", repo, "init", "--quiet", capture=False)
        git("-C", repo, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", url, commit, capture=False)
        if git("-C", repo, "rev-parse", "FETCH_HEAD^{commit}").strip() != commit:
            raise ValueError(f"{url}: fetched Git object differs from the approved commit")
        tree = git("-C", repo, "ls-tree", "-rz", commit)
        for entry in filter(None, tree.split("\0")):
            metadata, name = entry.split("\t", 1)
            if metadata.startswith("160000 "):
                raise ValueError(f"{url}: Git submodule {name} is unsupported in Core v0.2.0")
            if name.rsplit("/", 1)[-1] == ".gitattributes":
                attributes = git("-C", repo, "show", f"{commit}:{name}")
                if any("filter=lfs" in line.split() for line in attributes.splitlines()):
                    raise ValueError(f"{url}: Git LFS is unsupported in Core v0.2.0")
        git("-C", repo, "archive", "--format=tar", f"--output={output}", commit, capture=False)


def download_release(url, expected_digest, output):
    opener = build_opener(HttpsRedirects())
    try:
        with opener.open(url, timeout=60) as response, output.open("wb") as file:
            shutil.copyfileobj(response, file)
        digest = hashlib.sha256()
        with output.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected_digest:
            raise ValueError(f"{url}: Release artifact SHA-256 differs from the approved digest")
    except (OSError, ValueError):
        output.unlink(missing_ok=True)
        raise


def validate_source(tool, source):
    keys = {
        "type": tool["source_type"],
        "url": tool["url"],
        "ref": tool["version_ref"],
        "tracking": tool["tracking"],
    }
    if not isinstance(source, dict) or any(source.get(key) != value for key, value in keys.items()):
        raise ValueError(f"{tool['tool_id']}: source identity differs from the registry")
    if tool["source_type"] == "git":
        commit = matching(source.get("commit"), GIT_COMMIT, f"{tool['tool_id']} commit")
        if tool["tracking"] == "commit" and commit != tool["version_ref"]:
            raise ValueError(f"{tool['tool_id']}: commit differs from version.ref")
    elif source.get("sha256") != tool["expected_sha256"]:
        raise ValueError(f"{tool['tool_id']}: Release digest differs from source.sha256")


def resolve_sources(tools, previous, *, refresh=True, only=frozenset()):
    records = {}
    for tool in tools:
        tool_id = tool["tool_id"]
        record = {
            "type": tool["source_type"], "url": tool["url"],
            "ref": tool["version_ref"], "tracking": tool["tracking"],
        }
        existing = previous.get(tool_id)
        if existing and any(existing.get(key) != value for key, value in record.items()):
            existing = None
        forced = refresh and (not only or tool_id in only)
        if record["type"] == "git":
            record["commit"] = resolve_git(tool, existing, refresh=forced)
        else:
            record["sha256"] = tool["expected_sha256"]
            if existing is None or forced:
                with tempfile.TemporaryDirectory(prefix="lock-release-") as directory:
                    download_release(record["url"], record["sha256"], Path(directory) / "artifact")
        records[tool_id] = record
    return records


def stage_source(source, destination):
    if source["type"] == "git":
        git_archive(source["url"], source["commit"], destination / "source.tar")
    else:
        download_release(source["url"], source["sha256"], destination / "artifact")
