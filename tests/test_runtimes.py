import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from manager import build, registry


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)

    def local_registry(self, tools):
        config = yaml.safe_load(registry.CONFIG.read_text(encoding="utf-8"))
        config["tools"] = tools
        path = self.path / "tools.yaml"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        return registry.load_registry(path)

    def test_legacy_tools_are_only_external_metadata(self):
        configured = self.local_registry([{
            "id": "legacy-tool", "lifecycle": "legacy", "runtime": {"type": "external", "ref": "legacy"},
        }])
        self.assertEqual(configured.tools, [])
        metadata = {"legacy": {"status": "not_configured", "tools": ["legacy-tool"]}}
        self.assertEqual(configured.external_runtimes, metadata)
        build.prepare_context(self.path, {"tools": {}}, configured, {})
        manifest = json.loads((self.path / "tools.json").read_text())
        self.assertEqual(manifest["external_runtimes"], metadata)
        self.assertEqual(manifest["tools"], [])

    def test_python_interpreter_cannot_be_registered_as_an_apt_tool(self):
        with self.assertRaisesRegex(ValueError, "runtime dependencies"):
            self.local_registry([{
                "id": "python-demo", "source": {"type": "apt", "package": "python3.12"},
                "runtime": {"entrypoint": ["python3.12"]},
            }])

    def test_shared_conda_stages_one_installer_without_creating_tools(self):
        configured = self.local_registry([])
        installer = {"url": "https://example.org/miniforge.sh", "version": "1.0.0-1", "sha256": "b" * 64}

        def fake_download(_url, _digest, output):
            output.write_text("test installer")

        with patch.object(build.sources, "download_release", side_effect=fake_download) as download:
            build.prepare_context(self.path, {"tools": {}, "conda": installer}, configured, {})
        download.assert_called_once()
        self.assertEqual(sorted(path.name for path in (self.path / "conda").iterdir()), ["SHA256SUMS", "miniforge.sh"])
        self.assertIn("conda run", (self.path / "verify-core.sh").read_text())
        self.assertEqual(json.loads((self.path / "tools.json").read_text())["tools"], [])

    def test_python_spec_distinguishes_venv_and_conda(self):
        self.assertEqual(build.python_spec({"runtime_type": "native"}), "-")
        self.assertEqual(build.python_spec({"runtime_type": "python-venv", "python": "3.13"}), "venv:3.13")
        self.assertEqual(build.python_spec({"runtime_type": "conda", "python": "3.11"}), "conda:3.11")

    def test_conda_environments_are_created_by_the_locked_installer(self):
        bundle = self.path / "bundle" / "tool"
        bundle.mkdir(parents=True)
        (bundle / "artifact").write_text("#!/bin/sh\nexit 0\n")
        (bundle / "install.sh").write_text(
            'install -m 0755 "$ARTIFACT_PATH" "$INSTALL_PREFIX/bin/tool"\n'
            'printf "%s" "$PYTHON" > "$INSTALL_PREFIX/python-path.txt"\n'
        )
        (bundle.parent / "plan.tsv").write_text("tool\trelease\trecipe\ttool\tconda:3.11\n")
        fake = self.path / "conda"
        fake.write_text(
            '#!/bin/sh\n'
            'env=\n'
            'while [ $# -gt 0 ]; do [ "$1" = -p ] && { shift; env=$1; }; shift; done\n'
            'mkdir -p "$env/bin" "$env/conda-meta"\n'
            'printf \'#!/bin/sh\\necho 3.11\\n\' > "$env/bin/python"\n'
            'chmod 0755 "$env/bin/python"\n'
        )
        fake.chmod(0o755)
        subprocess.run([
            "sh", str(registry.ROOT / "docker/install-recipes.sh"), str(bundle.parent),
            str(self.path / "tools"), str(self.path / "links"), str(self.path / "envs"),
        ], check=True, capture_output=True, env=dict(os.environ, CONDA=str(fake)))
        environment = self.path / "envs" / "tool"
        self.assertEqual((self.path / "tools/tool/python-path.txt").read_text(), str(environment / "bin/python"))
        self.assertIn(str(environment / "bin/python"), (self.path / "links/tool").read_text())

    def test_recipe_directory_is_available_during_install(self):
        bundle = self.path / "bundle" / "tool"
        (bundle / "recipe").mkdir(parents=True)
        (bundle / "artifact").write_text("#!/bin/sh\nexit 0\n")
        (bundle / "recipe" / "vendor.txt").write_text("payload\n")
        (bundle / "recipe" / "install.sh").write_text(
            'install -m 0755 "$ARTIFACT_PATH" "$INSTALL_PREFIX/bin/tool"\n'
            'cp "$RECIPE_DIR/vendor.txt" "$INSTALL_PREFIX/vendor.txt"\n'
        )
        (bundle.parent / "plan.tsv").write_text("tool\trelease\trecipe\ttool\t-\n")
        subprocess.run([
            "sh", str(registry.ROOT / "docker/install-recipes.sh"),
            str(bundle.parent), str(self.path / "tools"), str(self.path / "links"), str(self.path / "envs"),
        ], check=True, capture_output=True)
        self.assertEqual((self.path / "tools/tool/vendor.txt").read_text(), "payload\n")
        self.assertTrue((self.path / "links/tool").is_symlink())

    @unittest.skipUnless(Path("/usr/bin/python3").is_file(), "system Python 3 required for venv smoke test")
    def test_python_recipes_can_use_independent_venvs(self):
        bundle = self.path / "bundle"
        bundle.mkdir()
        plan = []
        for name in ("a", "b"):
            source = bundle / name
            source.mkdir()
            entrypoint = f"fixture-{name}"
            (source / "artifact").write_text("import sys\nexec(sys.argv[1])\n")
            (source / "install.sh").write_text(f'install -m 0755 "$ARTIFACT_PATH" "$INSTALL_PREFIX/bin/{entrypoint}"\n')
            plan.append(f"{name}\trelease\trecipe\t{entrypoint}\t3\n")
        (bundle / "plan.tsv").write_text("".join(plan))
        links = self.path / "links"
        subprocess.run([
            "sh", str(registry.ROOT / "docker/install-recipes.sh"),
            str(bundle), str(self.path / "tools"), str(links), str(self.path / "envs"),
        ], check=True, capture_output=True)

        def launcher(tool, code, **kwargs):
            return subprocess.check_output([str(links / tool), code], text=True, **kwargs).strip()

        site = launcher("fixture-a", "import sysconfig; print(sysconfig.get_path('purelib'))")
        (Path(site) / "fixture_dependency.py").write_text("VALUE = 'venv-a'\n")
        self.assertEqual(launcher("fixture-a", "import fixture_dependency as m; print(m.VALUE)"), "venv-a")
        self.assertEqual(launcher(
            "fixture-b", "import importlib.util; print(importlib.util.find_spec('fixture_dependency'))",
            env=dict(os.environ, PYTHONPATH=site),
        ), "None")
