import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from manager import inventory


def manifest(target, version):
    return {
        "schema_version": 1, "platform": "linux/amd64", "target": target,
        "tools": [{
            "tool_id": "jq", "name": "jq", "category": "data", "version": version,
            "runtime": {"type": "native", "entrypoint": ["jq"]},
            "source": {"type": "apt", "package": "jq"},
            "architecture": "amd64", "installation_status": "installed",
            "verification_status": "passed",
        }],
    }


class InventoryTests(unittest.TestCase):
    def test_docs_use_newest_core_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cases = [("first", "core", "1.0", 1), ("latest", "core", "2.0", 2), ("other", "legacy", "1.1", 1)]
            for build, target, version, timestamp in cases:
                path = root / build / target / "linux-amd64" / "tools.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(manifest(target, version)))
                os.utime(path, (timestamp, timestamp))
            text = inventory.render_docs(inventory.select_inventories(root))
        self.assertIn("| core | linux/amd64 | jq | jq | data | 2.0 |", text)
        self.assertNotIn("| legacy |", text)
        self.assertNotIn("| 1.0 |", text)
        self.assertIn("| 2.0 | passed |", text)

    def test_recheck_reports_changed_apt_without_overwriting_build_status(self):
        tool = manifest("core", "1.0")["tools"][0]
        with (
            patch.object(inventory.shutil, "which", return_value=__file__),
            patch.object(inventory.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "2.0\tinstalled")),
        ):
            result = inventory.verify_tool(tool)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(tool["verification_status"], "passed")

    def test_cli_queries_existing_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tools.json"
            expected = manifest("legacy", "1.2")
            path.write_text(json.dumps(expected))
            command = [sys.executable, str(Path(inventory.__file__)), "--manifest", str(path)]
            self.assertEqual(subprocess.check_output([*command, "version", "jq"], text=True), "1.2\n")
            self.assertEqual(json.loads(subprocess.check_output([*command, "export", "--json"], text=True)), expected)
            self.assertEqual(
                json.loads(subprocess.check_output([*command, "info", "jq", "--format", "json"], text=True)),
                expected["tools"][0],
            )

    def test_cli_queries_external_status(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tools.json"
            expected = manifest("core", "1.2")
            legacy = {"status": "not_configured", "tools": []}
            expected["external_runtimes"] = {"legacy": legacy}
            path.write_text(json.dumps(expected))
            command = [sys.executable, str(Path(inventory.__file__)), "--manifest", str(path)]
            self.assertEqual(json.loads(subprocess.check_output([*command, "info", "--external", "legacy"])), legacy)
            self.assertEqual(json.loads(subprocess.check_output([*command, "export", "--json"])), expected)
            human = subprocess.check_output([*command, "info", "--external", "legacy", "--format", "text"], text=True)
            self.assertEqual(human.splitlines(), ["Runtime  legacy", "Status   Not configured"])

    def test_describe_overrides_presentation_without_touching_the_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "tools.json"
            expected = manifest("core", "1.0")
            expected["tools"][0]["description"] = "build text"
            path.write_text(json.dumps(expected))
            command = [sys.executable, str(Path(inventory.__file__)), "--manifest", str(path)]
            environment = dict(os.environ, KTOOLS_OVERRIDES=str(root / "overrides.json"))
            info = [*command, "info", "jq", "--format", "json"]

            subprocess.run([*command, "describe", "jq", "local text"], check=True, capture_output=True, env=environment)
            self.assertEqual(json.loads(subprocess.check_output(info, text=True, env=environment))["description"],
                             "local text")
            self.assertEqual(json.loads(path.read_text())["tools"][0]["description"], "build text")
            self.assertEqual(subprocess.check_output([*command, "describe", "--list"], text=True, env=environment),
                             "jq\tlocal text\n")

            subprocess.run([*command, "describe", "jq", "--clear"], check=True, capture_output=True, env=environment)
            self.assertEqual(json.loads(subprocess.check_output(info, text=True, env=environment))["description"],
                             "build text")
            self.assertEqual(json.loads((root / "overrides.json").read_text()), {"tools": {}})

    def test_list_default_tsv_and_aligned_table(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tools.json"
            expected = manifest("core", "1.2")
            expected["tools"].append({"tool_id": "tcpdump", "version": "4.99.6-2", "category": "traffic-analysis"})
            path.write_text(json.dumps(expected))
            command = [sys.executable, str(Path(inventory.__file__)), "--manifest", str(path)]
            plain = subprocess.check_output([*command, "list"], text=True)
            table = subprocess.check_output([*command, "list", "--format", "table"], text=True).splitlines()
            self.assertEqual(plain, "jq\t1.2\tdata\ntcpdump\t4.99.6-2\ttraffic-analysis\n")
            self.assertEqual(table[0].index("VERSION"), table[2].index("1.2"))
            self.assertEqual(table[0].index("VERSION"), table[3].index("4.99.6-2"))
            self.assertEqual(table[0].index("CATEGORY"), table[3].index("traffic-analysis"))

    def test_dictionary_state_reports_manual_download_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            empty, populated = Path(directory) / "empty", Path(directory) / "populated"
            empty.mkdir()
            populated.mkdir()
            (populated / "directories.txt").write_text("admin\n")
            with patch.object(inventory, "DICTIONARY_DIRS", (empty, populated)):
                state = inventory.dictionary_state()
        self.assertEqual(state["kind"], "dictionary-check")
        self.assertEqual(state["installed"], [str(populated)])
        self.assertIn("apt-get install -y seclists", state["install"])
        self.assertIn("danielmiessler/SecLists", state["clone"])
        self.assertIn("raft-medium-directories.txt", state["usage"])

    def test_cli_dictionary_hint_needs_no_manifest(self):
        command = [sys.executable, str(Path(inventory.__file__)), "--manifest", str(Path(inventory.__file__))]
        state = json.loads(subprocess.check_output([*command, "dictionaries", "--format", "json"]))
        self.assertEqual(state["schema_version"], 1)
        self.assertIn("seclists", state["paths"]["directory"])
        text = subprocess.check_output([*command, "dictionaries", "--format", "text"], text=True)
        self.assertIn("apt-get install -y seclists", text)
