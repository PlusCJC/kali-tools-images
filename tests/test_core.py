import io
import json
import os
from contextlib import redirect_stderr
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from manager import build, registry


class CoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.config = yaml.safe_load(registry.CONFIG.read_text(encoding="utf-8"))
        self.config["environment"].pop("conda", None)
        self.config["environment"].pop("packages", None)
        self.config["tools"] = [{
            "id": "nmap", "source": {"type": "apt"},
            "runtime": {"entrypoint": ["nmap"]},
            "verify": {"type": "command", "command": ["nmap", "--version"]},
        }]
        self.registry = self.registry_from_config()
        self.environment = {
            "kind": "environment-lock", "schema_version": 2, "platform": registry.PLATFORM,
            "base_image": f"{self.registry.image}@sha256:{'b' * 64}",
        }
        self.package = {
            "type": "apt", "package": "nmap", "architecture": "amd64",
            "version": "1:7.99-1", "sha256": "a" * 64,
        }
        self.lock = {
            "kind": "tool-lock", "schema_version": 3, "platform": registry.PLATFORM,
            "tools": {"nmap": self.package},
        }

    def registry_from_config(self):
        path = self.path / "tools.yaml"
        path.write_text(yaml.safe_dump(self.config), encoding="utf-8")
        return registry.load_registry(path)

    def test_display_verification_and_utilities_reuse_tool_and_environment_locks(self):
        tool = self.config["tools"][0]
        tool["name"] = "Nmap"
        tool["source"]["package"] = "nmap"
        tool["verify"]["command"] = ["nmap", "-h"]
        self.config["environment"]["packages"] = ["curl"]
        updated = self.registry_from_config()
        self.assertEqual(updated.tools[0]["name"], "Nmap")
        lock_path, env_path = self.path / "tools.lock.json", self.path / "environment.lock.json"
        build.write_json(lock_path, self.lock)
        build.write_json(env_path, self.environment)
        self.assertEqual(build.validated_lock(lock_path, updated.tools, updated.conda_installer), self.lock)
        self.assertEqual(build.validated_environment(env_path, updated), self.environment)

    def test_environment_lock_holds_only_the_kali_baseline(self):
        installer = {"version": "1.0.0-1", "url": "https://example.org/miniforge.sh", "sha256": "a" * 64}
        configured = self.registry._replace(conda_installer=installer)
        with patch.object(build, "resolve_base", return_value=f"{configured.image}@sha256:{'c' * 64}"):
            lock = build.environment_lock(configured)
        self.assertEqual(set(lock), {"kind", "schema_version", "platform", "base_image"})
        self.assertEqual(lock["schema_version"], 2)

    def test_environment_lock_rejects_a_conda_entry(self):
        path = self.path / "environment.lock.json"
        build.write_json(path, {**self.environment, "conda": {
            "version": "1.0.0-1", "url": "https://example.org/miniforge.sh", "sha256": "a" * 64,
        }})
        with self.assertRaisesRegex(ValueError, "v2 environment lock"):
            build.validated_environment(path, self.registry)

    def test_tool_lock_carries_the_declared_conda_installer(self):
        installer = {"version": "1.0.0-1", "url": "https://example.org/miniforge.sh", "sha256": "a" * 64}
        path = self.path / "tools.lock.json"
        build.write_json(path, self.lock)
        with self.assertRaisesRegex(ValueError, "Conda installer"):
            build.validated_lock(path, self.registry.tools, installer)
        build.write_json(path, {**self.lock, "conda": installer})
        self.assertEqual(build.validated_lock(path, self.registry.tools, installer)["conda"], installer)

    def test_disabled_tool_is_excluded(self):
        self.config["tools"][0]["enabled"] = False
        self.assertEqual(self.registry_from_config().tools, [])

    def configure_conda_tool(self):
        self.config["environment"]["conda"] = {
            "version": "1.0.0-1", "url": "https://example.org/miniforge.sh", "sha256": "a" * 64,
        }
        self.config["tools"] = [{
            "id": "cfg-tool", "category": "web",
            "source": {"type": "git", "url": "https://example.org/tool"},
            "version": {"tracking": "tag", "ref": "v1"},
            "install": {"type": "recipe"},
            "runtime": {"type": "conda", "python": "3.11", "entrypoint": ["cfg-tool"]},
        }]
        recipe = self.path / "recipes/cfg-tool/install.sh"
        recipe.parent.mkdir(parents=True)
        recipe.write_text("#!/bin/sh\n", encoding="utf-8")

    def test_conda_runtime_is_normalized_without_interpreter_packages(self):
        self.configure_conda_tool()
        with patch.object(registry, "ROOT", self.path):
            tool = self.registry_from_config().tools[0]
        self.assertEqual(tool["runtime_type"], "conda")
        self.assertEqual(tool["python"], "3.11")
        self.assertNotIn("runtime_packages", tool)
        self.assertEqual(tool["recipe"], "recipes/cfg-tool/install.sh")

    def test_verify_timeout_zero_disables_the_limit(self):
        with patch.dict(os.environ, {"VERIFY_TIMEOUT": "0"}):
            self.assertEqual(build.verify_timeout(), 0)
            context = self.path / "open"
            context.mkdir()
            build.prepare_context(context, self.lock, self.registry, self.environment)
        script = (context / "verify-core.sh").read_text()
        self.assertNotIn("timeout ", script)
        self.assertIn("nmap --version", script)

    def test_verify_script_summarises_failed_tools(self):
        context = self.path / "verify"
        context.mkdir()
        build.prepare_context(context, self.lock, self.registry, self.environment)
        script = (context / "verify-core.sh").read_text()
        self.assertIn('details="$details $1($2)"', script)
        self.assertIn("Tool verification failed:%s", script)

    def test_verify_timeout_is_validated(self):
        self.assertEqual(build.verify_timeout(120), 120)
        self.assertEqual(build.verify_timeout(0), 0)
        with self.assertRaisesRegex(ValueError, "verify timeout"):
            build.verify_timeout("soon")
        with self.assertRaisesRegex(ValueError, "verify timeout"):
            build.verify_timeout(-1)

    def test_wordlist_set_controls_installed_dictionaries(self):
        self.assertEqual(build.wordlists("basic"), "basic")
        for name, choice, expected in (("full", "full", True), ("none", "none", False)):
            context = self.path / name
            context.mkdir()
            build.prepare_context(context, self.lock, self.registry, self.environment, choice)
            self.assertEqual("seclists" in (context / "runtime-packages").read_text(), expected)
        with self.assertRaisesRegex(ValueError, "wordlists"):
            build.wordlists("huge")

    def test_apt_mirror_is_normalised_and_validated(self):
        self.assertEqual(build.apt_mirror(""), "")
        self.assertEqual(build.apt_mirror("http://mirror.example/kali"), "http://mirror.example/kali/")
        with self.assertRaisesRegex(ValueError, "APT mirror"):
            build.apt_mirror("ftp://example.org/kali")
        with self.assertRaisesRegex(ValueError, "APT mirror"):
            build.apt_mirror("http://example.org/kali|evil")

    def test_python_env_switch_overrides_declared_runtimes(self):
        declared_conda = {"tool_id": "a", "runtime_type": "conda", "python": "3.11"}
        as_venv = build.apply_python_env(registry.Registry("img", [declared_conda], {}, {"version": "1"}), "venv")
        self.assertEqual(as_venv.tools[0]["runtime_type"], "python-venv")
        self.assertEqual(as_venv.tools[0]["runtime_packages"], ["python3.11", "python3.11-venv"])

        native = {"tool_id": "b", "runtime_type": "native"}
        declared_venv = {
            "tool_id": "c", "runtime_type": "python-venv", "python": "3.13",
            "runtime_packages": ["python3.13", "python3.13-venv"],
        }
        as_conda = build.apply_python_env(
            registry.Registry("img", [native, declared_venv], {}, {"version": "1"}), "conda",
        )
        self.assertEqual(as_conda.tools[0], native)
        self.assertEqual(as_conda.tools[1]["runtime_type"], "conda")
        self.assertNotIn("runtime_packages", as_conda.tools[1])

    def test_python_env_choice_rejects_unknown_values_and_missing_installer(self):
        self.assertEqual(build.python_env("auto"), "auto")
        with self.assertRaisesRegex(ValueError, "python env"):
            build.python_env("wheel")
        with self.assertRaisesRegex(ValueError, "environment.conda"):
            build.apply_python_env(registry.Registry("img", [], {}, None), "conda")

    def test_conda_runtime_requires_a_configured_installer(self):
        self.configure_conda_tool()
        self.config["environment"].pop("conda")
        with patch.object(registry, "ROOT", self.path), self.assertRaisesRegex(ValueError, "environment.conda"):
            self.registry_from_config()

    def test_rejects_additional_target(self):
        with self.assertRaisesRegex(ValueError, "only build target"):
            registry.load_registry(target="legacy")

    def test_parses_only_the_index_record_matching_the_artifact(self):
        output = (
            "@package nmap\n"
            "Package: nmap\nVersion: 1:7.99-1\nArchitecture: amd64\n"
            f"SHA256: {self.package['sha256']}\n\n"
            f"'https://example.org/pool/nmap.deb' nmap.deb 400 SHA256:{self.package['sha256']}\n"
        )
        self.assertEqual(build.parse_apt_metadata(output, {"nmap": ""}), {"nmap": self.package})
        with self.assertRaisesRegex(ValueError, "architecture or version"):
            build.parse_apt_metadata(output, {"nmap": "7.98-1"})

    def test_tool_lock_reuses_approved_entries_until_refresh(self):
        self.assertEqual(build.apt_plan(self.registry.tools, self.lock["tools"]), ({"nmap": self.package}, {}))
        self.assertEqual(build.apt_plan(self.registry.tools, self.lock["tools"], refresh=True), ({}, {"nmap": ""}))
        self.assertEqual(
            build.apt_plan(self.registry.tools, self.lock["tools"], refresh=True, only={"nmap"}),
            ({}, {"nmap": ""}),
        )

    def test_only_added_or_changed_tools_need_package_metadata(self):
        self.config["tools"] = [
            {"id": "nmap", "source": {"type": "apt"}, "runtime": {"entrypoint": ["nmap"]}},
            {"id": "curl", "source": {"type": "apt"}, "runtime": {"entrypoint": ["curl"]}},
        ]
        previous = {**self.lock["tools"], "curl": {
            "type": "apt", "package": "curl", "architecture": "amd64", "version": "8.0-1", "sha256": "c" * 64,
        }}
        configured = self.registry_from_config()
        self.assertEqual(build.apt_plan(configured.tools, previous), ({"nmap": self.package, "curl": previous["curl"]}, {}))

        self.config["tools"].append({"id": "jq", "source": {"type": "apt"}, "runtime": {"entrypoint": ["jq"]}})
        configured = self.registry_from_config()
        reused, pending = build.apt_plan(configured.tools, previous)
        self.assertEqual(sorted(reused), ["curl", "nmap"])
        self.assertEqual(pending, {"jq": ""})

        removed = [tool for tool in configured.tools if tool["tool_id"] == "nmap"]
        self.assertEqual(build.apt_plan(removed, previous), ({"nmap": self.package}, {}))

    def test_new_environment_identifies_unavailable_tool_without_changing_tool_lock(self):
        stderr = io.StringIO()
        with patch.object(build, "lookup_apt", return_value={}) as lookup, redirect_stderr(stderr):
            build.check_environment_tools(self.environment, self.lock["tools"])
        lookup.assert_called_once_with(self.environment["base_image"], {"nmap": "1:7.99-1"}, allow_missing=True)
        self.assertIn("nmap: nmap=1:7.99-1 is unavailable", stderr.getvalue())
        self.assertEqual(self.lock["tools"]["nmap"], self.package)

    def test_build_rejects_mismatched_tool_before_docker(self):
        lock_path, env_path = self.path / "tools.lock.json", self.path / "environment.lock.json"
        build.write_json(lock_path, self.lock)
        build.write_json(env_path, self.environment)
        self.config["tools"][0]["source"]["package"] = "different-package"
        changed = self.registry_from_config()
        with (
            patch.object(build, "LOCK", lock_path),
            patch.object(build, "ENVIRONMENT_LOCK", env_path),
            patch.object(build, "load_registry", return_value=changed),
            patch.object(build, "docker") as docker,
            patch("sys.argv", ["build", "build"]),
            redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as error,
        ):
            build.main()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("locked APT package differs", stderr.getvalue())
        docker.assert_not_called()

    def test_build_context_separates_runtime_packages_and_tools(self):
        self.config["tools"][0]["verify"]["command"] = ["nmap", "--version", 'literal text; $HOME']
        self.config["environment"]["packages"] = ["ripgrep", "nmap", "curl", "curl", "python3"]
        configured = self.registry_from_config()
        build.prepare_context(self.path, self.lock, configured, self.environment)
        planned = (self.path / "packages.lock.tsv").read_text(encoding="utf-8")
        self.assertEqual(planned, f"nmap\tamd64\t1:7.99-1\t{'a' * 64}\n")
        self.assertEqual((self.path / "runtime-packages").read_text(), "curl\npython3\nripgrep\n")
        result = json.loads((self.path / "tools.json").read_text())
        self.assertEqual(result["kind"], "tool-inventory")
        self.assertEqual([tool["tool_id"] for tool in result["tools"]], ["nmap"])
        self.assertEqual(result["tools"][0]["version"], self.package["version"])
        subprocess.run(["sh", "-n", str(self.path / "verify-core.sh")], check=True)
        subprocess.run(["sh", "-n", str(self.path / "install-core.sh")], check=True)

    def test_environment_package_list_rejects_invalid_values(self):
        for packages in ("curl", ["--fix-broken"], ["curl=1.0"]):
            with self.subTest(packages=packages):
                self.config["environment"]["packages"] = packages
                with self.assertRaisesRegex(ValueError, "environment.packages"):
                    self.registry_from_config()

    def test_failed_runtime_verification_does_not_tag_image(self):
        image_id = f"sha256:{'c' * 64}"
        with (
            patch.object(build, "docker", side_effect=[None, image_id, None]) as docker,
            patch.object(
                build, "run_candidate", side_effect=subprocess.CalledProcessError(1, ["runtime-smoke"]),
            ) as smoke,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            build.build_image("test-core:0.7.1", self.lock, self.registry, self.environment)
        self.assertEqual(smoke.call_args.args[0], image_id)
        self.assertEqual([call.args[:2] for call in docker.call_args_list],
                         [("buildx", "build"), ("image", "inspect"), ("image", "rm")])


if __name__ == "__main__":
    unittest.main()
