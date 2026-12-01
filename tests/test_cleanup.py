import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from manager import cleanup


class CleanupTests(unittest.TestCase):
    def test_only_project_containers_and_images_are_selected(self):
        containers = cleanup.parse_containers(
            "a1\tkali-tool-images:core-0.7.1\r\n"
            "b2\tpentestgpt:latest\r\n"
            "c3\tkalilinux/kali-last-release:latest\r\n"
        )
        self.assertEqual(containers, [("a1", "kali-tool-images:core-0.7.1")])
        images = cleanup.parse_images(
            "kali-tool-images:core-0.7.1\tabcdef\r\n"
            "kali-tool-images:candidate-123\tabcdef\r\n"
            "ubuntu:24.04\t123456\r\n"
            "<none>:<none>\t999\r\n"
        )
        self.assertEqual(images, [
            ("kali-tool-images:core-0.7.1", "abcdef"),
            ("kali-tool-images:candidate-123", "abcdef"),
        ])

    def test_uninstall_removes_project_containers_before_images(self):
        calls = []

        def fake_docker(*args, capture=False, check=True):
            calls.append(args)
            if args[0] == "ps":
                return "a1\tkali-tool-images:core-0.7.1\nb2\tpentestgpt:latest\n"
            if args[0] == "images":
                return "kali-tool-images:core-0.7.1\tabcdef123456\n"
            return ""

        with patch.object(cleanup, "docker", side_effect=fake_docker):
            cleanup.uninstall()
        self.assertEqual(calls[2], ("rm", "--force", "a1"))
        self.assertEqual(calls[3], ("rmi", "kali-tool-images:core-0.7.1"))
        self.assertEqual(len(calls), 4)

    def test_dry_run_inspects_without_removing_anything(self):
        calls = []

        def fake_docker(*args, capture=False, check=True):
            calls.append(args)
            if args[0] == "ps":
                return "a1\tkali-tool-images:core-0.7.1\n"
            if args[0] == "images":
                return "kali-tool-images:core-0.7.1\tabcdef123456\n"
            return ""

        with patch.object(cleanup, "docker", side_effect=fake_docker):
            cleanup.uninstall(dry_run=True, with_cache=True, with_local=True)
        self.assertEqual(len(calls), 2)

    def test_local_artifacts_cover_releases_inventory_docs_and_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "inventory").mkdir()
            (root / "docs").mkdir()
            (root / "docs/TOOLS.md").write_text("x", encoding="utf-8")
            (root / "locks").mkdir()
            (root / "locks/tools.lock.candidate.json").write_text("{}", encoding="utf-8")
            with patch.object(cleanup, "ROOT", root):
                self.assertEqual(
                    [path.name for path in cleanup.local_artifacts()],
                    ["inventory", "TOOLS.md", "tools.lock.candidate.json"],
                )
