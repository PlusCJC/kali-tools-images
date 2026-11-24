import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from manager import build, conda, inventory, registry


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)

    def package(self, name):
        return {
            "architecture": "amd64", "version": "3.13.1-1",
            "sha256": "a" * 64, "artifact_url": f"https://example.org/{name}.deb",
        }

    def local_registry(self, extra_tool):
        config = yaml.safe_load(registry.CONFIG.read_text(encoding="utf-8"))
        config["tools"] = [config["tools"][0], extra_tool]
        path = self.path / "tools.yaml"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        return registry.load_registry(path)

    def test_legacy_tools_are_only_external_metadata(self):
        _, tools, metadata = self.local_registry({
            "id": "legacy-jq", "lifecycle": "legacy", "runtime": {"type": "external", "ref": "legacy"},
        })
        self.assertEqual([tool["tool_id"] for tool in tools], ["jq"])
        self.assertEqual(metadata, {"legacy": {"status": "not_configured", "tools": ["legacy-jq"]}})
        with self.assertRaisesRegex(ValueError, "only build target"):
            registry.load_registry(target="legacy")
        build.prepare_context(self.path, {
            "target": "core", "packages": {"jq": self.package("jq")}, "external_runtimes": metadata,
        }, tools)
        manifest = json.loads((self.path / "tools.json").read_text())
        self.assertEqual(manifest["external_runtimes"], metadata)
        self.assertEqual([tool["tool_id"] for tool in manifest["tools"]], ["jq"])

    def test_venv_interpreter_packages_are_required_in_lock(self):
        image, tools, _ = self.local_registry({
            "id": "python-demo", "source": {"type": "apt", "package": "python3"},
            "runtime": {"type": "python-venv", "python": "3", "entrypoint": ["python-demo"]},
        })
        lock = {
            "schema_version": 1, "target": "core", "platform": registry.PLATFORM,
            "base_image": f"{image}@sha256:{'c' * 64}",
            "inputs_sha256": registry.input_digest(image, tools),
            "packages": {name: self.package(name) for name in ("jq", "python3")}, "sources": {},
        }
        path = self.path / "tools.lock.json"
        build.write_lock(path, lock)
        with self.assertRaisesRegex(ValueError, "package set"):
            build.validated_lock(path, image, tools)
        lock["packages"]["python3-venv"] = self.package("python3-venv")
        build.write_lock(path, lock)
        build.prepare_context(self.path, build.validated_lock(path, image, tools), tools)
        inventory = json.loads((self.path / "tools.json").read_text())
        runtime = inventory["tools"][1]["runtime"]
        self.assertEqual(runtime["environment"], "/opt/kali-pentest/environments/python-demo")
        self.assertEqual(set(runtime["packages"]), {"python3", "python3-venv"})
        self.assertEqual((self.path / "sources/plan.tsv").read_text(),
                         "python-demo\tapt\tstandard\tpython-demo\t3\n")

    def test_conda_resolution_rejects_missing_artifact(self):
        resolution = {"actions": {
            "FETCH": [{"name": "python", "version": "3.11.0", "build": "abc_0",
                       "url": "https://example.org/conda/linux-64/python-3.11.0-abc_0.conda", "sha256": "a" * 64}],
            "LINK": [{"name": "python", "version": "3.11.0", "build_string": "abc_0"}],
        }}
        self.assertEqual(conda.parse_resolution(resolution)["python"]["version"], "3.11.0")
        resolution["actions"]["LINK"].append({"name": "openssl", "version": "3.5.0", "build_string": "def_0"})
        with self.assertRaisesRegex(ValueError, "every linked package"):
            conda.parse_resolution(resolution)

    def test_conda_recheck_reports_actual_build_mismatch(self):
        interpreter = self.path / "bin/python"
        interpreter.parent.mkdir()
        interpreter.write_text("")
        interpreter.chmod(0o755)
        metadata = self.path / "conda-meta/python.json"
        metadata.parent.mkdir()
        metadata.write_text(json.dumps({"name": "python", "version": "3.11.0", "build": "changed"}))
        record = {
            "tool_id": "python311", "source": {"type": "conda"}, "verification_status": "passed",
            "runtime": {
                "type": "conda", "entrypoint": [str(interpreter)], "environment": str(self.path),
                "packages": {"python": {"version": "3.11.0", "build": "abc_0"}},
            },
        }
        result = inventory.verify_tool(record)
        self.assertEqual(result["recheck_status"], "failed")
        self.assertEqual(result["errors"], ["Conda package python version or build differs from the lock"])

    @unittest.skipUnless(Path("/usr/bin/python3").is_file(), "system Python 3 required for venv smoke test")
    def test_two_venv_launchers_do_not_share_modules_or_pythonpath(self):
        bundle = self.path / "bundle"
        bundle.mkdir()
        (bundle / "plan.tsv").write_text("a\tapt\tstandard\tfixture-a\t3\nb\tapt\tstandard\tfixture-b\t3\n")
        links = self.path / "links"
        environments = self.path / "envs"
        subprocess.run([
            "sh", str(registry.ROOT / "docker/install-recipes.sh"),
            str(bundle), str(self.path / "tools"), str(links), str(environments),
        ], check=True, capture_output=True)

        def launcher(tool, code, **kwargs):
            return subprocess.check_output([str(links / tool), "-c", code], text=True, **kwargs).strip()

        site = launcher("fixture-a", "import sysconfig; print(sysconfig.get_path('purelib'))")
        (Path(site) / "fixture_dependency.py").write_text("VALUE = 'venv-a'\n")
        self.assertEqual(launcher("fixture-a", "import fixture_dependency as m; print(m.VALUE)"), "venv-a")
        self.assertEqual(launcher(
            "fixture-b", "import importlib.util; print(importlib.util.find_spec('fixture_dependency'))",
            env=dict(os.environ, PYTHONPATH=site),
        ), "None")
