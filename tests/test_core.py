import json
from contextlib import redirect_stderr
import io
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
        self.config["tools"] = self.config["tools"][:1]
        self.image, self.tools, self.external = self.registry_from(self.config)
        self.package = {
            "architecture": "amd64",
            "version": "1:1.8.0-1",
            "sha256": "a" * 64,
            "artifact_url": "https://example.org/pool/jq.deb",
        }

    def registry_from(self, config):
        path = self.path / "tools.yaml"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        return registry.load_registry(path)

    def lock(self):
        return {
            "schema_version": 1,
            "target": "core",
            "platform": "linux/amd64",
            "base_image": f"{self.image}@sha256:{'b' * 64}",
            "inputs_sha256": registry.input_digest(self.image, self.tools),
            "packages": {"jq": self.package, "python3": self.package},
            "external_runtimes": self.external,
        }

    def test_explicit_defaults_and_display_name_preserve_input_digest(self):
        tool = self.config["tools"][0]
        tool["name"] = "jq JSON processor"
        tool["source"]["package"] = "jq"
        tool["runtime"]["type"] = "native"
        tool["install"] = {"type": "standard"}
        tool["update"] = {"policy": "review"}
        image, tools, _ = self.registry_from(self.config)
        self.assertEqual(tools[0]["name"], "jq JSON processor")
        self.assertEqual(registry.input_digest(image, tools), registry.input_digest(self.image, self.tools))

    def test_disabled_tool_is_excluded(self):
        self.config["tools"][0]["enabled"] = False
        _, tools, _ = self.registry_from(self.config)
        self.assertEqual(tools, [])

    def test_rejects_additional_target(self):
        self.config["targets"]["legacy"] = self.config["targets"]["core"]
        with self.assertRaisesRegex(ValueError, "targets: expected a mapping with fields core"):
            self.registry_from(self.config)

    def test_parses_only_the_index_record_matching_the_artifact(self):
        output = (
            "@package jq\n"
            "Package: jq\nVersion: 1:1.8.0-1\nArchitecture: amd64\n"
            f"SHA256: {self.package['sha256']}\n\n"
            f"'{self.package['artifact_url']}' jq.deb 400 SHA256:{self.package['sha256']}\n"
        )
        self.assertEqual(build.parse_apt_metadata(output, {"jq": ""}), {"jq": self.package})
        with self.assertRaisesRegex(ValueError, "architecture or version"):
            build.parse_apt_metadata(output, {"jq": "1.7.0-1"})

    def test_build_rejects_stale_lock_before_docker(self):
        path = self.path / "tools.lock.json"
        build.write_lock(path, self.lock())
        self.assertEqual(build.validated_lock(path, self.image, self.tools, external_runtimes=self.external), self.lock())

        self.config["tools"][0]["verify"]["command"] = ["jq", "--help"]
        image, tools, external = self.registry_from(self.config)
        with (
            patch.object(build, "LOCK", path),
            patch.object(build, "load_registry", return_value=(image, tools, external)),
            patch.object(build, "docker") as docker,
            patch("sys.argv", ["build", "build"]),
            redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as error,
        ):
            build.main()
        self.assertEqual(error.exception.code, 1)
        self.assertIn("build inputs changed", stderr.getvalue())
        docker.assert_not_called()

    def test_build_context_and_generated_shell(self):
        self.tools[0]["verify"] = ["jq", "-n", '"line; text $HOME"']
        build.prepare_context(self.path, self.lock(), self.tools)
        planned = (self.path / "packages.lock.tsv").read_text(encoding="utf-8")
        self.assertEqual(planned, "".join(
            f"{name}\tamd64\t1:1.8.0-1\t{'a' * 64}\n" for name in ("jq", "python3")
        ))
        inventory = json.loads((self.path / "tools.json").read_text(encoding="utf-8"))
        self.assertEqual(inventory["tools"][0]["version"], self.package["version"])
        subprocess.run(["sh", "-n", str(self.path / "verify-core.sh")], check=True)
        subprocess.run(["sh", "-n", str(self.path / "install-core.sh")], check=True)

    def test_failed_runtime_verification_does_not_tag_image(self):
        image_id = f"sha256:{'c' * 64}"
        with (
            patch.object(build, "docker", side_effect=[None, image_id, None]) as docker,
            patch.object(
                build, "run_candidate", side_effect=subprocess.CalledProcessError(1, ["runtime-smoke"]),
            ) as smoke,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            build.build_image("test-core:0.1.0", self.lock(), self.tools)
        self.assertEqual(smoke.call_args.args[0], image_id)
        calls = [invocation.args[:2] for invocation in docker.call_args_list]
        self.assertEqual(calls, [("buildx", "build"), ("image", "inspect"), ("image", "rm")])


if __name__ == "__main__":
    unittest.main()
