import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from manager import build, release


def oci_fixture(path):
    blobs = {}

    def blob(value):
        content = json.dumps(value).encode()
        digest = hashlib.sha256(content).hexdigest()
        blobs[f"blobs/sha256/{digest}"] = content
        return {"digest": f"sha256:{digest}"}

    config = blob({"os": "linux", "architecture": "amd64"})
    manifest = blob({"config": config, "layers": []})
    attestation = blob({"config": blob({"os": "unknown", "architecture": "unknown"}), "layers": []})
    index = blob({"manifests": [manifest, attestation]})
    blobs["index.json"] = json.dumps({"manifests": [index]}).encode()
    with tarfile.open(path, "w") as archive:
        for name, content in blobs.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return index["digest"], manifest["digest"]


class ReleaseTests(unittest.TestCase):
    def test_selects_platform_manifest_from_index_id(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tar"
            image_id, manifest = oci_fixture(path)
            self.assertEqual(release.archive_manifest(path, image_id), manifest)
            with self.assertRaisesRegex(ValueError, "missing"):
                release.archive_manifest(path, "sha256:" + "a" * 64)

    def test_stable_pointer_rejects_concurrent_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for version in ("0.4.0", "0.5.0"):
                build.write_lock(root / version / "release.json", {"version": version})
            before = release.stable_token(root)
            release.activate(root, "0.4.0", before)
            release.activate(root, "0.4.0", before)
            with self.assertRaisesRegex(ValueError, "changed"):
                release.activate(root, "0.5.0", before)
            self.assertEqual(json.loads(release.stable_token(root))["version"], "0.4.0")

    def test_republishing_active_core_release_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build.write_lock(root / "0.6.0/release.json", {
                "version": "0.6.0", "targets": [{"image": "kali-tool-images:core-0.6.0"}],
            })
            release.activate(root, "0.6.0", None)
            before = release.stable_token(root)
            with patch.object(release, "export_target") as export:
                release.publish(root, "0.6.0")
                with self.assertRaisesRegex(ValueError, "release already exists"):
                    release.publish(root, "0.6.0", "0.4.0")
                export.assert_not_called()
            self.assertEqual(release.stable_token(root), before)

    def test_rollback_validates_all_archives_before_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            before = {"version": "0.5.0"}
            build.write_lock(root / "stable.json", before)
            targets = []
            for name in ("core", "legacy"):
                archive = root / "0.4.0" / name / "image.tar"
                archive.parent.mkdir(parents=True)
                image, manifest = oci_fixture(archive)
                targets.append({
                    "target": name, "platform": "linux/amd64", "image_id": image, "manifest_digest": manifest,
                    "archive_sha256": release.file_sha256(archive), "evidence": {},
                })
            build.write_lock(root / "0.4.0/release.json", {
                "schema_version": 1, "version": "0.4.0", "targets": targets,
            })
            archive.write_bytes(b"corrupt")
            with patch.object(build, "docker") as docker:
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    release.restore(root, "0.4.0", activate_stable=True)
                docker.assert_not_called()
            self.assertEqual(json.loads(release.stable_token(root)), before)
