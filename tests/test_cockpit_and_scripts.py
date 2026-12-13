# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for Hito 2: Cockpit backends, i18n parity, OU templates, and token-ctl.sh."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestCockpitAndScripts(unittest.TestCase):
    def test_i18n_key_parity_between_en_and_es(self) -> None:
        for plugin in ("ad-directory", "plasma-gpo"):
            en_path = REPO_ROOT / "server" / "cockpit" / plugin / "i18n" / "en.json"
            es_path = REPO_ROOT / "server" / "cockpit" / plugin / "i18n" / "es.json"
            en = json.loads(en_path.read_text(encoding="utf-8"))
            es = json.loads(es_path.read_text(encoding="utf-8"))
            self.assertEqual(set(en.keys()), set(es.keys()), f"i18n key mismatch in {plugin}")

    def test_ou_templates_schema(self) -> None:
        tpl_dir = REPO_ROOT / "examples" / "ou-templates"
        files = sorted(tpl_dir.glob("*.json"))
        self.assertGreaterEqual(len(files), 3)
        for path in files:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("profile", data)
            self.assertIsInstance(data.get("ous"), list)
            self.assertIsInstance(data.get("groups"), list)

    def test_ad_directory_bulk_csv_parser(self) -> None:
        mod = _load_module("ad_dir_backend", REPO_ROOT / "server" / "cockpit" / "ad-directory" / "backend.py")
        fake_state = {
            "base_dn": "DC=ad,DC=example,DC=internal",
            "ous": [{"name": "Users", "rel_dn": "OU=Users"}],
            "users": [{"username": "existing.user"}],
            "password_policy": {"min_length": 8, "complexity": "on"},
        }
        csv_text = (
            "username;given_name;surname;password;ou;groups;workstations\n"
            ";Jane;Doe;StrongPass9!;OU=Users;Engineering;WKST-01\n"
            "existing.user;Old;User;;OU=Users;Engineering;WKST-02\n"
            "bad.pw;Bob;Weak;123;OU=Users;;\n"
        )
        rows = mod.parse_bulk_rows({"csv_text": csv_text, "existing_mode": "skip"}, fake_state)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["username"], "j.doe")
        self.assertEqual(rows[0]["status"], "create")
        self.assertEqual(rows[0]["workstations"], ["WKST-01"])
        self.assertEqual(rows[1]["status"], "skip")
        self.assertEqual(rows[2]["status"], "error")

    def test_plasma_gpo_sanitizers(self) -> None:
        mod = _load_module("plasma_gpo_backend", REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "backend.py")
        fp = mod._sanitize_flatpak_apps([
            "org.libreoffice.LibreOffice",
            {"id": "org.gimp.GIMP", "state": "absent"},
            {"id": "invalid;rm -rf /", "state": "install"},
        ])
        self.assertEqual(len(fp), 2)
        self.assertEqual(fp[0], {"id": "org.libreoffice.LibreOffice", "state": "install"})
        self.assertEqual(fp[1], {"id": "org.gimp.GIMP", "state": "absent"})

    def test_plasma_gpo_sddm_theme_selector_matches_engine(self) -> None:
        """Cockpit SDDM theme choices match the engine whitelist and are translated EN/ES."""
        sys.path.insert(0, str(REPO_ROOT))
        from server.api.gpo_engine import SDDM_THEME_STYLES

        js = (REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "app.js").read_text(encoding="utf-8")
        self.assertIn('makeChoiceSelect("sddm_theme_style"', js)
        for style in SDDM_THEME_STYLES:
            self.assertIn(f'["{style}", "sddm_theme_{style}"]', js)
        for lang in ("en", "es"):
            d = json.loads((REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
            for key in ("fld_sddm_theme", "sddm_theme_unset", "hint_sddm_theme", *(f"sddm_theme_{s}" for s in SDDM_THEME_STYLES)):
                self.assertTrue(d.get(key), f"{lang}:{key}")

    def test_plasma_gpo_wallpaper_preview_is_library_only(self) -> None:
        mod = _load_module("plasma_gpo_backend_wp", REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "backend.py")
        with tempfile.TemporaryDirectory() as td:
            wp_dir = Path(td) / "wallpapers"
            wp_dir.mkdir()
            (wp_dir / "corp.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
            (wp_dir / "notes.txt").write_text("not an image", encoding="utf-8")
            (Path(td) / "secret.jpg").write_bytes(b"\xff\xd8\xffsecret")
            mod.WALLPAPER_DIR = str(wp_dir)

            ok = mod.wallpaper_data("corp.png")
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["mime"], "image/png")
            self.assertEqual(ok["size"], 12)
            self.assertTrue(ok["data_b64"])

            for bad in ("", "notes.txt", "../secret.jpg", "missing.jpg", "/etc/passwd"):
                self.assertFalse(mod.wallpaper_data(bad)["ok"], bad)

    def test_token_ctl_cli_lifecycle(self) -> None:
        script = REPO_ROOT / "server" / "scripts" / "token-ctl.sh"
        with tempfile.TemporaryDirectory() as td:
            env = {
                **os.environ,
                "LINUX_AD_GPO_APP_ROOT": str(REPO_ROOT),
                "LINUX_AD_GPO_TOKENS_DIR": td,
            }
            out_file = Path(td) / "agent.token"
            res_create = subprocess.run(
                ["bash", str(script), "create", "ext-test", "extension:read", "--out", str(out_file)],
                capture_output=True, text=True, env=env, check=True,
            )
            self.assertTrue(json.loads(res_create.stdout)["ok"])
            self.assertTrue(out_file.is_file())
            self.assertGreaterEqual(len(out_file.read_text(encoding="utf-8").strip()), 32)

            res_list = subprocess.run(
                ["bash", str(script), "list"], capture_output=True, text=True, env=env, check=True,
            )
            listed = json.loads(res_list.stdout)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["role"], "extension:read")
            self.assertTrue(listed[0]["enabled"])

            res_rev = subprocess.run(
                ["bash", str(script), "revoke", "ext-test"], capture_output=True, text=True, env=env, check=True,
            )
            self.assertFalse(json.loads(res_rev.stdout)["enabled"])

    def test_client_agent_installer_contract_v1_hooks(self) -> None:
        """Verify Contract v1 XDG_DATA_DIRS (<dir>/share, R-14) and Polkit USB actions (R-20)."""
        installer = (REPO_ROOT / "client" / "lib" / "02-gpo-agent.sh").read_text(encoding="utf-8")
        self.assertIn('_gpo_data="${_gpo_data:+${_gpo_data}:}${_dir}/share"', installer)
        self.assertIn('action.id.indexOf("org.freedesktop.udisks2.filesystem-mount") === 0', installer)
        self.assertIn('action.id.indexOf("org.freedesktop.udisks2.encrypted-unlock") === 0', installer)


if __name__ == "__main__":
    unittest.main()
