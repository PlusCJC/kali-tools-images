import hashlib
import json
import os
from pathlib import Path
from io import BytesIO
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from manager import build, registry, sources


class SourceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.commit = "a" * 40
        self.program = b"#!/bin/sh\nprintf '%s\\n' fixture\n"
        self.digest = hashlib.sha256(self.program).hexdigest()
        self.url = "https://example.org/program"

    def test_annotated_tag_locks_the_peeled_commit(self):
        tool = {
            "version_ref": "v1", "tracking": "tag", "update_policy": "review", "url": self.url,
        }
        with patch.object(sources, "git", return_value=(
            f"{'f' * 40}\trefs/tags/v1\n{self.commit}\trefs/tags/v1^{{}}\n"
        )):
            self.assertEqual(sources.resolve_git(tool, None), self.commit)

    def test_release_hash_is_checked_before_staging(self):
        artifact = self.root / "artifact"
        opener = Mock()
        opener.open.side_effect = lambda *_args, **_kw: BytesIO(self.program)
        with patch.object(sources, "build_opener", return_value=opener):
            sources.download_release(self.url, self.digest, artifact)
            self.assertEqual(artifact.read_bytes(), self.program)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                sources.download_release(self.url, "b" * 64, artifact)
        self.assertFalse(artifact.exists())

    def test_original_git_commit_is_used_at_build_time(self):
        source = {"type": "git", "url": self.url, "commit": self.commit}
        with patch.object(sources, "git_archive") as archive:
            sources.stage_source(source, self.root)
        archive.assert_called_once_with(self.url, self.commit, self.root / "source.tar")

    def test_git_archive_remains_at_the_locked_commit_after_branch_moves(self):
        repo = self.root / "repo"
        repo.mkdir()

        def local_git(*args, capture=True):
            return subprocess.run(
                ["git", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
                 "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
                 "-c", "user.email=fixture@example.invalid", *args],
                check=True, text=True, stdout=subprocess.PIPE if capture else None,
                env=dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null"),
            ).stdout

        local_git("-C", str(repo), "init", "-q", "-b", "main")
        data = repo / "sample.txt"
        data.write_text("locked content\n")
        local_git("-C", str(repo), "add", "--", "sample.txt")
        local_git("-C", str(repo), "commit", "-qm", "Initial fixture")
        tool = {
            "version_ref": "main", "tracking": "branch", "update_policy": "review", "url": repo.as_uri(),
        }
        with patch.object(sources, "git", side_effect=local_git):
            locked = sources.resolve_git(tool, None)
            data.write_text("new content\n")
            local_git("-C", str(repo), "commit", "-qam", "Update fixture")
            self.assertNotEqual(sources.resolve_git(tool, None), locked)
            snapshot = self.root / "source.tar"
            sources.git_archive(tool["url"], locked, snapshot)
        with tarfile.open(snapshot) as archive:
            extracted = archive.extractfile("sample.txt")
            self.assertIsNotNone(extracted)
            self.assertEqual(extracted.read(), b"locked content\n")

    def test_stages_build_context_and_inventory_for_release(self):
        tool = registry.normalize_tool({
            "source": {"type": "release", "url": self.url, "sha256": self.digest},
            "version": {"tracking": "release", "ref": "v1"},
            "runtime": {"entrypoint": ["fixture-release"]},
        }, "fixture-release", "active", "tool")
        record = {"type": "release", "url": self.url, "ref": "v1", "tracking": "release", "sha256": self.digest}
        configured = registry.Registry("example.org/kali", [tool], {}, None)
        with patch.object(sources, "stage_source") as stage:
            build.prepare_context(self.root, {
                "tools": {"fixture-release": record},
            }, configured, {})
        stage.assert_called_once_with(record, self.root / "sources/fixture-release")
        documents = json.loads((self.root / "tools.json").read_text())
        self.assertEqual(documents["tools"][0]["version"], "v1")
        self.assertEqual(documents["tools"][0]["source"], {"type": "release"})
        self.assertEqual((self.root / "sources/plan.tsv").read_text(),
                         "fixture-release\trelease\tstandard\tfixture-release\t-\n")

    def test_recipe_must_produce_executable_and_can_retry(self):
        bundle = self.root / "bundle"
        source = bundle / "fixture"
        source.mkdir(parents=True)
        (bundle / "plan.tsv").write_text("fixture\tgit\trecipe\tfixture-git\t-\n")
        with tarfile.open(source / "source.tar", "w") as archive:
            entry = tarfile.TarInfo("sample.sh")
            entry.size = len(self.program)
            archive.addfile(entry, BytesIO(self.program))
        script = source / "install.sh"
        script.write_text("exit 0\n")
        command = ["sh", str(registry.ROOT / "docker/install-recipes.sh"), str(bundle)]
        failure = subprocess.run(
            [*command, str(self.root / "first/tools"), str(self.root / "first/links"), str(self.root / "first/envs")],
            capture_output=True, text=True,
        )
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("missing executable", failure.stderr)
        self.assertFalse((self.root / "first/links/fixture-git").exists())

        script.write_text('install -m 0755 "$SOURCE_DIR/sample.sh" "$INSTALL_PREFIX/bin/fixture-git"\n')
        links = self.root / "retry/links"
        subprocess.run([*command, str(self.root / "retry/tools"), str(links), str(self.root / "retry/envs")],
                       check=True, capture_output=True)
        result = subprocess.run([str(links / "fixture-git")], check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout, "fixture\n")
