# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end HTTP integration tests for linux-ad-gpo Core API (Contract v1)."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from server.api import CONTRACT_VERSION
from server.api.ad_directory import ADDirectory
from server.api.config import ServerConfig
from server.api.server import ApiContext, create_server
from server.api.tokens import TokenStore


class TestCoreApiServer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)

        self.sysvol = root / "sysvol"
        (self.sysvol / "policies").mkdir(parents=True)
        (self.sysvol / "policies" / "corp-base.json").write_text(
            json.dumps({
                "name": "Corp Base",
                "scope": "machine",
                "rules": {
                    "disable_sleep": True,
                    "flatpak_enabled": True,
                    "flatpak_apps": [{"id": "org.libreoffice.LibreOffice", "state": "install"}],
                },
            }),
            encoding="utf-8",
        )
        (self.sysvol / "links.json").write_text(
            json.dumps([
                {"gpo_id": "corp-base", "target_type": "ou", "target_id": "ou=workstations", "enabled": True}
            ]),
            encoding="utf-8",
        )

        self.wallpapers = root / "wallpapers"
        self.wallpapers.mkdir()
        (self.wallpapers / "corp.jpg").write_bytes(b"\xff\xd8\xff\xe0FAKEJPEG")
        (root / "secret.txt").write_text("top-secret", encoding="utf-8")

        self.ext_dir = root / "extensions.d"
        self.ext_dir.mkdir()
        (self.ext_dir / "sample-ext.json").write_text(
            json.dumps({
                "id": "sample-ext",
                "name": "Sample Extension",
                "version": "1.0.0",
                "contract_version": "1.0",
                "description": "Integration test extension",
                "ui_url": "https://dc01.ad.example.internal:8443/",
            }),
            encoding="utf-8",
        )

        self.tokens_dir = root / "tokens.d"
        store = TokenStore(self.tokens_dir)
        _, self.tok_agent = store.create_token("agent-1", "agent")
        _, self.tok_ext = store.create_token("ext-1", "extension:read")
        _, self.tok_admin = store.create_token("admin-1", "admin")

        self.audit_path = root / "audit.jsonl"

        base_dn = "DC=ad,DC=example,DC=internal"

        def fake_ldb(args: list[str]) -> str:
            joined = " ".join(args)
            if "defaultNamingContext" in args:
                return f"dn:\ndefaultNamingContext: {base_dn}\n\n"
            if "(objectClass=organizationalUnit)" in joined:
                return (
                    f"dn: OU=Workstations,{base_dn}\n"
                    "ou: Workstations\n"
                    "description: Managed endpoints\n\n"
                )
            if "(objectCategory=computer)" in joined or "samaccountname=wkst-01$" in joined.lower():
                return (
                    f"dn: CN=WKST-01,OU=Workstations,{base_dn}\n"
                    "cn: WKST-01\n"
                    "sAMAccountName: WKST-01$\n"
                    "dNSHostName: wkst-01.ad.example.internal\n"
                    "operatingSystem: Linux\n"
                    "userAccountControl: 4096\n\n"
                )
            if "(objectClass=group)" in joined:
                return (
                    f"dn: CN=Engineering,OU=Groups,{base_dn}\n"
                    "cn: Engineering\n"
                    f"member: CN=Alice,OU=Users,{base_dn}\n\n"
                )
            return ""

        cfg = ServerConfig(
            domain="ad.example.internal",
            dc_hostname="dc01",
            dc_role="primary",
            bind_host="127.0.0.1",
            api_port=0,
            tls_enabled=False,
            tokens_dir=str(self.tokens_dir),
            extensions_dir=str(self.ext_dir),
            inventory_dir=str(root / "inventory"),
            wallpapers_dir=str(self.wallpapers),
            thumb_cache_dir=str(root / "thumbs"),
            audit_log_path=str(self.audit_path),
            sysvol_gpo_dir=str(self.sysvol),
            require_token=True,
        )
        ad = ADDirectory(domain=cfg.domain, runner=fake_ldb)
        # Disable loopback bypass so real token RBAC is enforced in tests
        ctx = ApiContext(cfg, directory=ad, allow_loopback_admin=False)
        self.httpd = create_server(cfg, ctx)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=2)
        self._tmp.cleanup()

    def _req(
        self,
        path: str,
        *,
        method: str = "GET",
        token: str | None = None,
        body: dict | None = None,
    ) -> tuple[int, bytes, str]:
        headers = {}
        data = None
        if token is not None:
            headers["X-API-Token"] = token
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read(), resp.getheader("Content-Type", "")
        finally:
            conn.close()

    def test_health_is_public(self) -> None:
        code, raw, _ = self._req("/api/v1/health")
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["contract_version"], CONTRACT_VERSION)
        self.assertEqual(data["domain"], "ad.example.internal")

    def test_auth_enforcement_401_and_403(self) -> None:
        code, _, _ = self._req("/api/v1/gpo?host=WKST-01")
        self.assertEqual(code, 401)

        code, _, _ = self._req("/api/v1/gpo?host=WKST-01", token="invalid-secret")
        self.assertEqual(code, 401)

        # Agent cannot read directory or inventory list
        code, _, _ = self._req("/api/v1/directory/computers", token=self.tok_agent)
        self.assertEqual(code, 403)
        code, _, _ = self._req("/api/v1/inventory", token=self.tok_agent)
        self.assertEqual(code, 403)

        # Extension cannot POST inventory or fetch agent GPO
        code, _, _ = self._req("/api/v1/inventory", method="POST", token=self.tok_ext, body={"host": "WKST-01"})
        self.assertEqual(code, 403)

        # Verify auth failures were logged to audit.jsonl
        audit_entries = [json.loads(line) for line in self.audit_path.read_text(encoding="utf-8").splitlines()]
        actions = [e["action"] for e in audit_entries]
        self.assertIn("auth.failed", actions)
        self.assertIn("auth.forbidden", actions)

    def test_gpo_evaluation_endpoint(self) -> None:
        code, raw, _ = self._req("/api/v1/gpo?host=WKST-01&user=alice", token=self.tok_agent)
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["policies"], ["Corp Base"])
        self.assertTrue(data["rules"]["disable_sleep"])
        self.assertEqual(data["rules"]["flatpak_apps"][0]["id"], "org.libreoffice.LibreOffice")

    def test_inventory_upsert_and_extension_read(self) -> None:
        payload = {
            "host": "wkst-01",
            "mac": "aa-bb-cc-dd-ee-ff",
            "distro": "fedora",
            "agent_version": "2.0.0",
            "active_user": "alice",
            "policies": ["Corp Base"],
            "extensions": {"sample-ext": {"version": "1.0.0", "status": "active"}},
        }
        code, raw, _ = self._req("/api/v1/inventory", method="POST", token=self.tok_agent, body=payload)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["mac"], "AA:BB:CC:DD:EE:FF")

        # Second report without MAC preserves previously learned MAC
        code, raw, _ = self._req(
            "/api/v1/inventory",
            method="POST",
            token=self.tok_agent,
            body={"host": "wkst-01", "active_user": "bob"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["mac"], "AA:BB:CC:DD:EE:FF")

        # Extension reads inventory and directory
        code, raw, _ = self._req("/api/v1/inventory", token=self.tok_ext)
        self.assertEqual(code, 200)
        hosts = json.loads(raw)["hosts"]
        self.assertEqual(len(hosts), 1)
        self.assertEqual(hosts[0]["host"], "WKST-01")
        self.assertEqual(hosts[0]["mac"], "AA:BB:CC:DD:EE:FF")

        code, raw, _ = self._req("/api/v1/directory/computers", token=self.tok_ext)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["computers"][0]["ou_rel"], "OU=Workstations")

        code, raw, _ = self._req("/api/v1/directory/ous", token=self.tok_ext)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["ous"][0]["name"], "Workstations")

        code, raw, _ = self._req("/api/v1/directory/groups", token=self.tok_ext)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["groups"][0]["name"], "Engineering")

        code, raw, _ = self._req("/api/v1/extensions", token=self.tok_ext)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["extensions"][0]["id"], "sample-ext")

    def test_wallpapers_and_traversal_protection(self) -> None:
        code, raw, ctype = self._req("/api/v1/wallpapers/corp.jpg", token=self.tok_agent)
        self.assertEqual(code, 200)
        self.assertEqual(ctype, "image/jpeg")
        self.assertTrue(raw.startswith(b"\xff\xd8\xff"))

        code, _, _ = self._req("/api/v1/wallpapers/..%2Fsecret.txt", token=self.tok_agent)
        self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()
