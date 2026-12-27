# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit & integration tests for zero-shell compressed HTTPS backup & restore."""

from __future__ import annotations

import io
import os
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from client.agent.backup_client import pack_folder_targz, safe_extract_targz, sync_folder_backup_https  # noqa: E402
from server.api.backup_store import BackupStore, inspect_targz  # noqa: E402
from server.api.config import ServerConfig  # noqa: E402
from server.api.server import ApiContext, LinuxAdGpoHTTPServer  # noqa: E402
from server.api.tokens import TokenStore  # noqa: E402


class TestBackupHttps(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        tokens_dir = self.base / "tokens.d"
        tokens_dir.mkdir(parents=True)
        ts = TokenStore(tokens_dir)
        _, self.agent_token = ts.create_token("test-agent", role="agent")
        self.cfg = ServerConfig(
            domain="ad.example.internal",
            bind_host="127.0.0.1",
            api_port=0,
            tls_enabled=False,
            tokens_dir=str(tokens_dir),
            inventory_dir=str(self.base / "inv"),
            backup_dir=str(self.base / "backups"),
            wallpapers_dir=str(self.base / "wp"),
            extensions_dir=str(self.base / "ext"),
            audit_log_path=str(self.base / "audit.jsonl"),
        )
        self.ctx = ApiContext(self.cfg, tokens=ts, allow_loopback_admin=False)
        self.srv = LinuxAdGpoHTTPServer(("127.0.0.1", 0), self.ctx)
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def test_pack_excludes_and_rejects_traversal(self) -> None:
        src = self.base / "src"
        (src / "notes").mkdir(parents=True)
        (src / "notes" / "essay.txt").write_text("hola mundo", encoding="utf-8")
        (src / "big.iso").write_bytes(b"x" * 16)
        (src / ".cache").mkdir()
        (src / ".cache" / "junk.bin").write_bytes(b"junk")

        blob, count, _sha = pack_folder_targz(src)
        self.assertEqual(count, 1)
        self.assertEqual(inspect_targz(blob), 1)

        # Build malicious archive with ../escape
        bad = io.BytesIO()
        with tarfile.open(fileobj=bad, mode="w:gz") as tf:
            data = b"evil"
            info = tarfile.TarInfo(name="../escape.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        with self.assertRaises(ValueError):
            inspect_targz(bad.getvalue())
        with self.assertRaises(ValueError):
            safe_extract_targz(bad.getvalue(), self.base / "out")

    def test_pc_replacement_restores_without_wiping_and_rotates_prev(self) -> None:
        # PC1 creates a file and uploads backup
        pc1_docs = self.base / "pc1" / "Documents"
        pc1_state = self.base / "pc1" / "state"
        pc1_docs.mkdir(parents=True)
        (pc1_docs / "tarea.txt").write_text("version 1", encoding="utf-8")

        r1 = sync_folder_backup_https(
            server_url=self.url, token=self.agent_token,
            username="student1", folder_name="Documents",
            local_dir=pc1_docs, state_dir=pc1_state, host="PC1",
        )
        self.assertTrue(r1["ok"], f"r1 failed: {r1}")
        self.assertEqual(r1["action"], "uploaded")
        self.assertEqual(r1["files"], 1)

        # Unchanged run skips upload
        r1b = sync_folder_backup_https(
            server_url=self.url, token=self.agent_token,
            username="student1", folder_name="Documents",
            local_dir=pc1_docs, state_dir=pc1_state, host="PC1",
        )
        self.assertTrue(r1b["ok"])
        self.assertEqual(r1b["action"], "unchanged")

        # PC1 updates file -> rotates .prev.tar.gz
        (pc1_docs / "tarea.txt").write_text("version 2", encoding="utf-8")
        r1c = sync_folder_backup_https(
            server_url=self.url, token=self.agent_token,
            username="student1", folder_name="Documents",
            local_dir=pc1_docs, state_dir=pc1_state, host="PC1",
        )
        self.assertTrue(r1c["ok"])
        self.assertEqual(r1c["action"], "uploaded")
        self.assertTrue((Path(self.cfg.backup_dir) / "student1" / "Documents.prev.tar.gz").is_file())
        self.assertEqual(os.stat(Path(self.cfg.backup_dir) / "student1").st_mode & 0o777, 0o700)

        # PC2 (replacement machine, empty folder, NO stamp) -> restores automatically, NEVER wipes!
        pc2_docs = self.base / "pc2" / "Documents"
        pc2_state = self.base / "pc2" / "state"
        pc2_docs.mkdir(parents=True)
        r2 = sync_folder_backup_https(
            server_url=self.url, token=self.agent_token,
            username="student1", folder_name="Documents",
            local_dir=pc2_docs, state_dir=pc2_state, host="PC2",
        )
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["action"], "restored")
        self.assertEqual((pc2_docs / "tarea.txt").read_text(encoding="utf-8"), "version 2")

        # Server anti-wipe guard: direct empty archive upload rejected with PermissionError / 409
        empty_blob, empty_count, _ = pack_folder_targz(self.base / "empty_dir")
        self.assertEqual(empty_count, 0)
        with self.assertRaises(PermissionError):
            self.ctx.backups.save_backup("student1", "Documents", empty_blob, host="PC2")

        # preserve_newer=True: never overwrite a newer local file with an older backup entry
        pc3_docs = self.base / "pc3" / "Documents"
        pc3_docs.mkdir(parents=True)
        newer_file = pc3_docs / "tarea.txt"
        newer_file.write_text("newer local work", encoding="utf-8")
        future_ts = newer_file.stat().st_mtime + 3600
        os.utime(newer_file, (future_ts, future_ts))
        saved_blob, _ = self.ctx.backups.read_backup("student1", "Documents")
        safe_extract_targz(saved_blob, pc3_docs, preserve_newer=True)
        self.assertEqual(newer_file.read_text(encoding="utf-8"), "newer local work")

    def test_backup_user_quota_and_min_free_floor(self) -> None:
        from unittest import mock
        from server.api.backup_store import StorageQuotaError

        src = self.base / "quota_src"
        src.mkdir()
        (src / "a.bin").write_bytes(b"X" * 4096)
        blob, _, _ = pack_folder_targz(src)

        store = BackupStore(
            self.base / "quota_root",
            max_archive_bytes=1024 * 1024,
            max_user_bytes=len(blob) + 100,
            min_free_bytes=0,
        )
        # First archive fits within user quota
        store.save_backup("q_user", "Documents", blob, host="PC1")
        # Second folder pushes total over max_user_bytes -> StorageQuotaError
        with self.assertRaises(StorageQuotaError) as cm:
            store.save_backup("q_user", "Desktop", blob, host="PC1")
        self.assertEqual(str(cm.exception), "user_quota_exceeded")

        # min_free_bytes floor protects Samba/AD from disk exhaustion
        low_store = BackupStore(
            self.base / "low_disk_root",
            max_archive_bytes=1024 * 1024,
            max_user_bytes=0,
            min_free_bytes=10 * 1024 * 1024,
        )
        fake_usage = mock.Mock(total=100 * 1024 * 1024, used=95 * 1024 * 1024, free=5 * 1024 * 1024)
        with mock.patch("server.api.backup_store.shutil.disk_usage", return_value=fake_usage):
            with self.assertRaises(StorageQuotaError) as cm2:
                low_store.save_backup("q_user", "Documents", blob, host="PC1")
            self.assertEqual(str(cm2.exception), "disk_space_low")


if __name__ == "__main__":
    unittest.main()
