import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from manager import build, registry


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

    def test_targets_select_only_their_tools_and_base(self):
        core_image, core = registry.load_registry(target="core")
        venv_image, venv = registry.load_registry(target="venv-demo")
        legacy_image, legacy = registry.load_registry(target="legacy")
        self.assertEqual([tool["tool_id"] for tool in core], ["jq"])
        self.assertEqual([tool["tool_id"] for tool in venv], ["jq", "python-demo"])
        self.assertEqual([tool["tool_id"] for tool in legacy], ["legacy-jq"])
        self.assertEqual(legacy[0]["runtime_type"], "container")
        self.assertEqual(venv_image, core_image)
        self.assertNotEqual(legacy_image, core_image)
        self.assertNotEqual(build.lock_paths("legacy"), build.lock_paths("core"))

    def test_legacy_lock_cannot_build_core(self):
        image, tools = registry.load_registry(target="legacy")
        lock = {
            "schema_version": 1, "target": "legacy", "platform": registry.PLATFORM,
            "base_image": f"{image}@sha256:{'c' * 64}",
            "inputs_sha256": registry.input_digest(image, tools, "legacy"),
            "packages": {name: self.package(name) for name in ("jq", "python3")}, "sources": {},
        }
        path = self.path / "legacy.tools.lock.json"
        build.write_lock(path, lock)
        self.assertEqual(build.validated_lock(path, image, tools, "legacy"), lock)
        with self.assertRaisesRegex(ValueError, "expected a v1 lock for core"):
            build.validated_lock(path, image, tools)
        build.prepare_context(self.path, lock, tools)
        inventory = json.loads((self.path / "tools.json").read_text())
        self.assertEqual(inventory["target"], "legacy")
        self.assertEqual(inventory["tools"][0]["runtime"]["type"], "container")

    def test_venv_interpreter_packages_are_required_in_lock(self):
        image, tools = registry.load_registry(target="venv-demo")
        lock = {
            "schema_version": 1, "target": "venv-demo", "platform": registry.PLATFORM,
            "base_image": f"{image}@sha256:{'c' * 64}",
            "inputs_sha256": registry.input_digest(image, tools, "venv-demo"),
            "packages": {name: self.package(name) for name in ("jq", "python3")}, "sources": {},
        }
        path = self.path / "venv-demo.tools.lock.json"
        build.write_lock(path, lock)
        with self.assertRaisesRegex(ValueError, "package set"):
            build.validated_lock(path, image, tools, "venv-demo")
        lock["packages"]["python3-venv"] = self.package("python3-venv")
        build.write_lock(path, lock)
        build.prepare_context(self.path, build.validated_lock(path, image, tools, "venv-demo"), tools)
        inventory = json.loads((self.path / "tools.json").read_text())
        runtime = inventory["tools"][1]["runtime"]
        self.assertEqual(runtime["environment"], "/opt/kali-pentest/environments/python-demo")
        self.assertEqual(set(runtime["packages"]), {"python3", "python3-venv"})
        self.assertEqual((self.path / "sources/plan.tsv").read_text(),
                         "python-demo\tapt\tstandard\tpython-demo\t3\n")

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
