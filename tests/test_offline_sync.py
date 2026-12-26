# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for async offline folder sync ('Roaming Light')."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))

from agent.offline_sync import build_rsync_command, sync_user_offline_folders  # noqa: E402


class TestOfflineSync(unittest.TestCase):
    def test_build_rsync_command_options(self) -> None:
        cmd = build_rsync_command(
            "/home/u/Documents/",
            "u@fs.ad.example.org:/srv/roaming/u/Documents/",
            max_size="25m",
            bwlimit_kbps=512,
            excludes=[".cache", "*.iso"],
            dry_run=True,
        )
        self.assertEqual(cmd[0], "rsync")
        self.assertIn("-az", cmd)
        self.assertIn("--update", cmd)
        self.assertIn("--dry-run", cmd)
        self.assertIn("--max-size=25m", cmd)
        self.assertIn("--bwlimit=512", cmd)
        self.assertIn("*.iso", cmd)
        ssh_arg = cmd[cmd.index("-e") + 1]
        self.assertIn("GSSAPIAuthentication=yes", ssh_arg)
        self.assertIn("BatchMode=yes", ssh_arg)

    def test_first_run_pulls_before_pushing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            calls: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with mock.patch("agent.offline_sync.shutil.which", return_value="/usr/bin/fake"):
                res = sync_user_offline_folders(
                    home,
                    "j.doe",
                    "fs.ad.example.org",
                    "/srv/roaming",
                    folders=("Documents",),
                    runner=fake_run,
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["phases"], ["pull", "push"])
            self.assertTrue(calls[0][-2].startswith("j.doe@fs.ad.example.org:"))
            self.assertTrue(calls[1][-1].startswith("j.doe@fs.ad.example.org:"))

            # Second run finds pull stamp -> pushes first, then pulls
            calls.clear()
            with mock.patch("agent.offline_sync.shutil.which", return_value="/usr/bin/fake"):
                res2 = sync_user_offline_folders(
                    home,
                    "j.doe",
                    "fs.ad.example.org",
                    "/srv/roaming",
                    folders=("Documents",),
                    runner=fake_run,
                )
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["phases"], ["push", "pull"])

    def test_offline_failure_returns_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()

            def fake_fail(cmd, **kwargs):
                return SimpleNamespace(returncode=255, stdout="", stderr="Network is unreachable")

            with mock.patch("agent.offline_sync.shutil.which", return_value="/usr/bin/fake"):
                res = sync_user_offline_folders(
                    home,
                    "j.doe",
                    "fs.ad.example.org",
                    "/srv/roaming",
                    folders=("Documents",),
                    runner=fake_fail,
                )
            self.assertFalse(res["ok"])
            self.assertIn("unreachable", res["error"])

    def test_rejects_invalid_remote_base(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = sync_user_offline_folders(td, "j.doe", "fs.ad.example.org", "relative/../bad")
            self.assertFalse(res["ok"])
            self.assertIn("Invalid remote base path", res["error"])


if __name__ == "__main__":
    unittest.main()
