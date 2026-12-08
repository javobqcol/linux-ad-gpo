# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for scoped API tokens (tokens.d/) and structured JSONL audit log."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from server.api.audit import AuditLogger
from server.api.tokens import TokenStore, role_satisfies


class TestTokensAndAudit(unittest.TestCase):
    def test_token_lifecycle_and_role_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = TokenStore(td)
            self.assertFalse(store.has_any_enabled_tokens())

            rec_agent, tok_agent = store.create_token("agent-fleet", "agent")
            rec_ext, tok_ext = store.create_token("ext-monitor", "extension:read")
            rec_adm, tok_adm = store.create_token("ops-admin", "admin")

            self.assertTrue(store.has_any_enabled_tokens())
            self.assertEqual(store.authenticate(tok_agent), rec_agent)
            self.assertEqual(store.authenticate(tok_ext), rec_ext)
            self.assertEqual(store.authenticate(tok_adm), rec_adm)
            self.assertIsNone(store.authenticate("wrong-token"))

            self.assertTrue(role_satisfies("admin", "agent"))
            self.assertTrue(role_satisfies("admin", "extension:read"))
            self.assertTrue(role_satisfies("agent", "agent"))
            self.assertFalse(role_satisfies("agent", "extension:read"))
            self.assertFalse(role_satisfies("extension:read", "agent"))

            # Plaintext token must never be stored on disk
            stored_text = (Path(td) / "agent-fleet.json").read_text(encoding="utf-8")
            self.assertNotIn(tok_agent, stored_text)

            # Revocation disables token cleanly
            self.assertTrue(store.revoke_token("agent-fleet"))
            self.assertIsNone(store.authenticate(tok_agent))

    def test_audit_logger_writes_valid_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "audit.jsonl"
            audit = AuditLogger(log_file)
            audit.record(
                action="inventory.upsert",
                actor="agent-fleet",
                role="agent",
                target="WKST-01",
                ok=True,
                source_ip="192.168.10.50",
                details={"mac": "AA:BB:CC:DD:EE:FF"},
            )
            lines = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            entry = json.loads(lines[0])
            self.assertEqual(entry["action"], "inventory.upsert")
            self.assertEqual(entry["actor"], "agent-fleet")
            self.assertEqual(entry["target"], "WKST-01")
            self.assertTrue(entry["ok"])
            self.assertTrue(entry["ts"].endswith("Z"))
            self.assertEqual(entry["details"]["mac"], "AA:BB:CC:DD:EE:FF")


if __name__ == "__main__":
    unittest.main()
