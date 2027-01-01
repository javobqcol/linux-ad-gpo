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
        for plugin in ("ad-directory", "plasma-gpo", "gpo-wizard", "client-deploy"):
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

    def test_plasma_gpo_r07_scope_compatibility_and_dry_run(self) -> None:
        """R-07: scope compatibility check, link rejection on mismatch, and dry-run evaluation."""
        mod = _load_module("plasma_gpo_backend_r07", REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "backend.py")
        self.assertTrue(mod.is_link_scope_compatible("machine", "ou"))
        self.assertTrue(mod.is_link_scope_compatible("machine", "group"))
        self.assertTrue(mod.is_link_scope_compatible("machine", "computer"))
        self.assertFalse(mod.is_link_scope_compatible("machine", "user"))
        self.assertTrue(mod.is_link_scope_compatible("user", "ou"))
        self.assertTrue(mod.is_link_scope_compatible("user", "group"))
        self.assertTrue(mod.is_link_scope_compatible("user", "user"))
        self.assertFalse(mod.is_link_scope_compatible("user", "computer"))

        with tempfile.TemporaryDirectory() as td:
            mod.BASE_DIR = td
            mod.POLICIES_DIR = str(Path(td) / "policies")
            mod.LINKS_FILE = str(Path(td) / "links.json")
            mod.SAM_LDB = str(Path(td) / "missing-sam.ldb")
            Path(mod.POLICIES_DIR).mkdir()
            (Path(mod.POLICIES_DIR) / "m1.json").write_text(
                json.dumps({"name": "Machine Base", "scope": "machine", "rules": {"disable_baloo": True}}),
                encoding="utf-8",
            )
            (Path(mod.LINKS_FILE)).write_text(
                json.dumps([{"id": "l1", "target_type": "computer", "target_id": "wkst-01", "gpo_id": "m1", "enabled": True}]),
                encoding="utf-8",
            )
            res = mod.evaluate_effective(json.dumps({"host": "WKST-01", "user": ""}))
            self.assertTrue(res["ok"])
            self.assertEqual(res["policies"], ["Machine Base"])
            self.assertEqual(res["rules"].get("disable_baloo"), True)

            err = mod.evaluate_effective(json.dumps({"host": ""}))
            self.assertFalse(err["ok"])

    def test_ad_directory_r18_clear_dont_expire_passwd(self) -> None:
        """R-18: clearing UF_DONT_EXPIRE_PASSWD (0x10000) preserves all other UAC bits."""
        mod = _load_module("ad_dir_backend_r18", REPO_ROOT / "server" / "cockpit" / "ad-directory" / "backend.py")
        captured: list[tuple[str, str, str | None]] = []

        def fake_search(ldap_filter, attrs, base_dn=None, scope=None):
            return [{"dn": ["CN=Jane Doe,OU=Users,DC=ad,DC=example,DC=internal"], "useraccountcontrol": ["66048"]}]

        def fake_set(dn, attr, value):
            captured.append((dn, attr, value))

        mod.ldb_search = fake_search
        mod.set_ldb_attr = fake_set
        changed = mod.clear_dont_expire_passwd("j.doe", "DC=ad,DC=example,DC=internal")
        self.assertTrue(changed)
        self.assertEqual(captured, [("CN=Jane Doe,OU=Users,DC=ad,DC=example,DC=internal", "userAccountControl", "512")])

    def test_ad_directory_r19_resolve_ou_prefers_real_ou_users(self) -> None:
        """R-19: 'Users' resolves to OU=Users when OU=Users exists, not CN=Users."""
        mod = _load_module("ad_dir_backend_r19", REPO_ROOT / "server" / "cockpit" / "ad-directory" / "backend.py")
        existing = [{"name": "Users", "rel_dn": "OU=Users"}, {"name": "Operations", "rel_dn": "OU=Operations,OU=Users"}]
        base = "DC=ad,DC=example,DC=internal"
        self.assertEqual(mod.resolve_ou_rel("Users", base, existing), "OU=Users")
        self.assertEqual(mod.resolve_ou_rel("OU=Users", base, existing), "OU=Users")
        self.assertEqual(mod.resolve_ou_rel("CN=Users", base, existing), "")
        self.assertEqual(mod.resolve_ou_rel("Users", base, []), "")

    def test_client_auth_r18_r19_contracts(self) -> None:
        """R-18 & R-19: SDDM preflight/change flow + onInformationMessage, SSSD chpass/entry_cache_user_timeout, Arch PAM chauthtok."""
        sddm_sh = (REPO_ROOT / "client" / "lib" / "01-base-sddm.sh").read_text(encoding="utf-8")
        self.assertIn("function onInformationMessage(message)", sddm_sh)
        self.assertIn("/api/v1/password/preflight", sddm_sh)
        self.assertIn("/api/v1/password/change", sddm_sh)
        self.assertIn("Change Password & Sign In", sddm_sh)

        join_sh = (REPO_ROOT / "client" / "lib" / "00-ad-join.sh").read_text(encoding="utf-8")
        self.assertIn("chpass_provider = ad", join_sh)
        self.assertIn("entry_cache_user_timeout = 60", join_sh)
        self.assertIn("password   required                    pam_sss.so", join_sh)

    def test_r09_group_picker_and_r10_wallpaper_fit_ui_contracts(self) -> None:
        """R-09: ad-directory group picker/chips; R-10: plasma-gpo fit modes match engine whitelist + SDDM QML."""
        sys.path.insert(0, str(REPO_ROOT))
        from server.api.gpo_engine import WALLPAPER_FIT_MODES

        ad_js = (REPO_ROOT / "server" / "cockpit" / "ad-directory" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function createGroupPicker(", ad_js)
        self.assertIn("grpPicker.getValues()", ad_js)

        gpo_js = (REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "app.js").read_text(encoding="utf-8")
        for mode in WALLPAPER_FIT_MODES:
            self.assertIn(f'["{mode}", "wp_fit_{mode}"]', gpo_js)

        sddm_sh = (REPO_ROOT / "client" / "lib" / "01-base-sddm.sh").read_text(encoding="utf-8")
        self.assertIn("config.backgroundFillMode", sddm_sh)
        for qml_mode in ("Image.PreserveAspectCrop", "Image.PreserveAspectFit", "Image.Pad", "Image.Stretch"):
            self.assertIn(qml_mode, sddm_sh)

    def test_ad_directory_r13_rfc2307_helpers_and_provisioning(self) -> None:
        """R-13: RFC2307 uidNumber/gidNumber/unixHomeDirectory/loginShell validators & Samba provisioning."""
        mod = _load_module("ad_dir_backend_r13", REPO_ROOT / "server" / "cockpit" / "ad-directory" / "backend.py")
        self.assertIsNone(mod.parse_rfc2307_id("", "uidNumber"))
        self.assertEqual(mod.parse_rfc2307_id("10050", "uidNumber"), 10050)
        with self.assertRaises(ValueError):
            mod.parse_rfc2307_id("500", "uidNumber")
        with self.assertRaises(ValueError):
            mod.parse_rfc2307_id("abc", "uidNumber")

        self.assertEqual(mod.validate_unix_path("/home/j.doe", "unixHomeDirectory"), "/home/j.doe")
        self.assertEqual(mod.validate_unix_path("", "loginShell"), "")
        with self.assertRaises(ValueError):
            mod.validate_unix_path("relative/path", "unixHomeDirectory")
        with self.assertRaises(ValueError):
            mod.validate_unix_path("/home/../root", "unixHomeDirectory")

        summary = mod.compute_rfc2307_summary(
            [{"uid_number": 10000}, {"uid_number": 10005}, {"uid_number": None}],
            [{"name": "Domain Users", "gid_number": 10000}, {"name": "IT", "gid_number": 10002}],
        )
        self.assertEqual(summary, {"next_uid": 10006, "next_gid": 10003, "domain_users_gid": 10000})

        samba_sh = (REPO_ROOT / "server" / "modules" / "01-samba-ad.sh").read_text(encoding="utf-8")
        self.assertIn("--use-rfc2307", samba_sh)
        self.assertIn("idmap_ldb:use rfc2307 = yes", samba_sh)
        self.assertIn("gidNumber: 10000", samba_sh)

    def test_small_ui_polish_batch_contracts(self) -> None:
        """Small UI Polish (5/5): Effective Result labels, password eye toggles, workstation picker, preview scaling."""
        gpo_js = (REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function getRuleHumanLabel(", gpo_js)
        self.assertIn("eff-rule-label", gpo_js)
        self.assertIn("function applyWallpaperPreviewStyle(", gpo_js)
        self.assertIn("WP_VIRTUAL_SCREEN_W", gpo_js)

        ad_js = (REPO_ROOT / "server" / "cockpit" / "ad-directory" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function wrapPasswordInput(", ad_js)
        self.assertIn("function createWorkstationPicker(", ad_js)
        self.assertIn("wsPicker.getValues()", ad_js)
        self.assertNotIn('window.prompt(t("prompt_workstations"))', ad_js)

        sddm_sh = (REPO_ROOT / "client" / "lib" / "01-base-sddm.sh").read_text(encoding="utf-8")
        for svg in ("eye-dark.svg", "eye-off-dark.svg", "eye-light.svg", "eye-off-light.svg"):
            self.assertIn(svg, sddm_sh)
        self.assertGreaterEqual(sddm_sh.count("property bool showPass: false"), 3)

    def test_r11_share_ctl_lifecycle_and_smb_decoupling(self) -> None:
        """R-11: pure AD DC smb.conf + include shares.conf, share-ctl.sh lifecycle, and NFSv4 sec sanitizer."""
        samba_sh = (REPO_ROOT / "server" / "modules" / "01-samba-ad.sh").read_text(encoding="utf-8")
        self.assertIn("include = /etc/samba/shares.conf", samba_sh)
        for dead_stanza in ("[wallpapers]", "[shared]", "[software]"):
            self.assertNotIn(dead_stanza, samba_sh)

        gpo_js = (REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("STATE?.shares", gpo_js)
        self.assertIn("nfs_sec_krb5", gpo_js)

        mod = _load_module("plasma_gpo_backend_r11", REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "backend.py")
        cleaned = mod._sanitize_shared_resources([
            {"protocol": "smb", "source": "//fs01.ad.example.internal/dept", "mode": "rw"},
            {"protocol": "nfs", "source": "fs01.ad.example.internal:/exports/docs", "mode": "rw", "sec": "krb5p"},
            {"protocol": "nfs", "source": "fs01.ad.example.internal:/exports/legacy", "mode": "ro", "sec": "invalid"},
        ])
        self.assertEqual(len(cleaned), 3)
        self.assertNotIn("sec", cleaned[0])
        self.assertEqual(cleaned[1]["sec"], "krb5p")
        self.assertEqual(cleaned[2]["sec"], "krb5")

        script = REPO_ROOT / "server" / "scripts" / "share-ctl.sh"
        with tempfile.TemporaryDirectory() as td:
            env = {
                **os.environ,
                "LINUX_AD_GPO_APP_ROOT": str(REPO_ROOT),
                "LINUX_AD_GPO_SHARES_D": str(Path(td) / "shares.d"),
                "LINUX_AD_GPO_SHARES_CONF": str(Path(td) / "shares.conf"),
                "LINUX_AD_GPO_SHARES_ROOT": str(Path(td) / "data"),
            }
            res_add = subprocess.run(
                ["bash", str(script), "add", "projects", "--mode", "rw", "--group", "Engineering", "--no-acls", "--no-reload"],
                capture_output=True, text=True, env=env, check=True,
            )
            add_data = json.loads(res_add.stdout)
            self.assertTrue(add_data["ok"])
            self.assertTrue((Path(td) / "data" / "projects").is_dir())
            inc_txt = (Path(td) / "shares.conf").read_text(encoding="utf-8")
            self.assertIn("[projects]", inc_txt)
            self.assertIn('valid users = @"Engineering"', inc_txt)
            self.assertIn("read only = no", inc_txt)

            # Reserved share name is rejected
            bad = subprocess.run(
                ["bash", str(script), "add", "sysvol", "--no-acls", "--no-reload"],
                capture_output=True, text=True, env=env, check=False,
            )
            self.assertNotEqual(bad.returncode, 0)

            listed = json.loads(subprocess.check_output(["bash", str(script), "list"], text=True, env=env))
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["name"], "projects")

            res_rm = subprocess.run(
                ["bash", str(script), "remove", "projects", "--delete-data", "--no-reload"],
                capture_output=True, text=True, env=env, check=True,
            )
            self.assertTrue(json.loads(res_rm.stdout)["data_deleted"])
            self.assertFalse((Path(td) / "data" / "projects").exists())
            self.assertNotIn("[projects]", (Path(td) / "shares.conf").read_text(encoding="utf-8"))

    def test_r41_per_user_share_mode_and_harden_migration(self) -> None:
        """R-41: per-user/home mode disables group-rwx inheritance and hardens existing subdirs to 0700/0600."""
        script = REPO_ROOT / "server" / "scripts" / "share-ctl.sh"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "data"
            env = {
                **os.environ,
                "LINUX_AD_GPO_APP_ROOT": str(REPO_ROOT),
                "LINUX_AD_GPO_SHARES_D": str(Path(td) / "shares.d"),
                "LINUX_AD_GPO_SHARES_CONF": str(Path(td) / "shares.conf"),
                "LINUX_AD_GPO_SHARES_ROOT": str(root),
            }
            # 1) Create via 'home' alias -> normalized to 'per-user'
            res_add = subprocess.run(
                ["bash", str(script), "add", "Users", "--mode", "home", "--group", "Domain Users", "--no-acls", "--no-reload"],
                capture_output=True, text=True, env=env, check=True,
            )
            add_data = json.loads(res_add.stdout)
            self.assertEqual(add_data["mode"], "per-user")
            inc_txt = (Path(td) / "shares.conf").read_text(encoding="utf-8")
            self.assertIn("[Users]", inc_txt)
            self.assertIn("hide unreadable = yes", inc_txt)
            self.assertIn("access based share enum = yes", inc_txt)
            self.assertIn("inherit permissions = no", inc_txt)
            self.assertIn("inherit acls = no", inc_txt)
            self.assertIn("force directory mode = 0700", inc_txt)
            self.assertIn("force create mode = 0600", inc_txt)
            self.assertNotIn("2770", inc_txt)

            # list reports mode == "per-user"
            listed = json.loads(subprocess.check_output(["bash", str(script), "list"], text=True, env=env))
            self.assertEqual(listed[0]["mode"], "per-user")

            # 2) Simulate legacy over-permissive user subdirectories and harden them
            alice_dir = root / "Users" / "alice"
            alice_file = alice_dir / "secret.txt"
            alice_dir.mkdir(parents=True)
            alice_file.write_text("private", encoding="utf-8")
            os.chmod(alice_dir, 0o2770)
            os.chmod(alice_file, 0o660)

            dry = json.loads(subprocess.check_output(
                ["bash", str(script), "harden-per-user", "Users", "--dry-run", "--no-reload"],
                text=True, env=env,
            ))
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["subdirs"], ["alice"])
            self.assertEqual(os.stat(alice_dir).st_mode & 0o777, 0o770)

            hardened = json.loads(subprocess.check_output(
                ["bash", str(script), "harden-per-user", "Users", "--no-acls", "--no-reload"],
                text=True, env=env,
            ))
            self.assertTrue(hardened["ok"])
            self.assertEqual(hardened["mode"], "per-user")
            self.assertEqual(os.stat(alice_dir).st_mode & 0o7777, 0o700)
            self.assertEqual(os.stat(alice_file).st_mode & 0o7777, 0o600)

    def test_r23_flatpak_catalog_search_and_offline_fallback(self) -> None:
        """R-23: Flatpak search supports Flathub API v2, offline neutral catalog fallback, and UI wiring."""
        mod = _load_module("plasma_gpo_backend_r23", REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "backend.py")
        # Empty query returns popular neutral built-in apps without hitting the network
        pop = mod.search_flatpak("", allow_remote=False)
        self.assertTrue(pop["ok"])
        self.assertEqual(pop["source"], "catalog")
        self.assertGreaterEqual(len(pop["results"]), 10)

        # Offline query matches built-in catalog by human name ('gimp' -> org.gimp.GIMP)
        off = mod.search_flatpak("gimp", allow_remote=False)
        self.assertTrue(off["ok"])
        self.assertTrue(off["offline"])
        self.assertEqual(off["results"][0]["id"], "org.gimp.GIMP")

        gpo_js = (REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "app.js").read_text(encoding="utf-8")
        self.assertIn("search_flatpak", gpo_js)
        self.assertIn("fp-search-dropdown", gpo_js)

    def test_r08_gpo_wizard_presets_conflicts_and_create_and_link(self) -> None:
        """R-08: gpo-wizard loads extension wizard_presets, detects conflicts, and creates+links standard GPOs."""
        mod = _load_module("gpo_wizard_backend_r08", REPO_ROOT / "server" / "cockpit" / "gpo-wizard" / "backend.py")
        with tempfile.TemporaryDirectory() as td:
            ext_dir = Path(td) / "extensions.d"
            ext_dir.mkdir()
            (ext_dir / "sample-ext.json").write_text(json.dumps({
                "id": "sample-ext",
                "name": "Sample Extension",
                "wizard_presets": [{
                    "id": "kiosk-mode",
                    "scope": "user",
                    "label": {"en": "Kiosk Profile", "es": "Perfil Quiosco"},
                    "description": {"en": "Locked profile", "es": "Perfil bloqueado"},
                    "suggested_ou": "OU=Users",
                    "rules": {"block_usb_storage": True, "block_incognito": True, "unknown_key_ignored": True},
                }],
            }), encoding="utf-8")
            ext_presets = mod.load_extension_presets(ext_dir)
            self.assertEqual(len(ext_presets), 1)
            self.assertEqual(ext_presets[0]["source"], "Sample Extension")
            self.assertEqual(ext_presets[0]["rules"], {"block_usb_storage": True, "block_incognito": True})

            pol_dir = Path(td) / "policies"
            pol_dir.mkdir()
            links_file = Path(td) / "links.json"
            mod.POLICIES_DIR = str(pol_dir)
            mod.LINKS_FILE = str(links_file)
            mod.CORE.POLICIES_DIR = str(pol_dir)
            mod.CORE.LINKS_FILE = str(links_file)
            mod.CORE.AUDIT_LOG = str(Path(td) / "audit.jsonl")

            # Incompatible scope/target rejected
            bad = mod.create_and_link(json.dumps({
                "name": "Bad Link", "scope": "machine",
                "rules": {"disable_baloo": True},
                "link_now": True, "target_type": "user", "target_id": "alice",
            }))
            self.assertFalse(bad["ok"])

            # Valid create + link in one step
            ok1 = mod.create_and_link(json.dumps({
                "name": "Shared Policy", "scope": "user",
                "rules": {"block_usb_storage": True, "block_incognito": True},
                "link_now": True, "target_type": "ou", "target_id": "ou=users", "target_label": "OU=Users",
            }))
            self.assertTrue(ok1["ok"])
            self.assertTrue(ok1["linked"])
            self.assertTrue((pol_dir / f"{ok1['id']}.json").is_file())

            # Conflict detection flags overlapping rule with opposite value on same OU
            c_res = mod.check_conflicts_cmd(json.dumps({
                "scope": "user", "target_type": "ou", "target_id": "ou=users",
                "rules": {"block_usb_storage": False, "block_incognito": True},
            }))
            self.assertTrue(c_res["ok"])
            self.assertEqual(len(c_res["conflicts"]), 1)
            self.assertEqual(c_res["conflicts"][0]["key"], "block_usb_storage")

    def test_r22_client_deploy_validators_and_version_classification(self) -> None:
        """R-22: client-deploy classifies agent versions, validates hosts/tasks, and passes secrets only via env."""
        mod = _load_module("client_deploy_backend_r22", REPO_ROOT / "server" / "cockpit" / "client-deploy" / "backend.py")
        ver = mod.read_latest_agent_version(REPO_ROOT / "client")
        self.assertNotEqual(ver, "unknown")
        self.assertEqual(mod.classify_agent_status(ver, ver), "up_to_date")
        self.assertEqual(mod.classify_agent_status("1.9.0", ver), "outdated")
        self.assertEqual(mod.classify_agent_status("", ver), "not_installed")

        self.assertEqual(mod.parse_host_list("10.10.0.114, WKST-01; wkst-01"), ["10.10.0.114", "WKST-01"])
        with self.assertRaises(ValueError):
            mod.parse_host_list("bad;rm -rf /")
        self.assertEqual(mod.parse_tasks(["agent", "base", "agent", "bogus"]), ["agent", "base"])
        with self.assertRaises(ValueError):
            mod.parse_tasks(["bogus"])

        # Security guardrail: deploy.sh receives secrets strictly via env, never in CLI argv
        backend_src = (REPO_ROOT / "server" / "cockpit" / "client-deploy" / "backend.py").read_text(encoding="utf-8")
        self.assertNotIn("--ssh-pass", backend_src)
        self.assertNotIn("--ad-pass", backend_src)
        self.assertIn('env["SUDO_PASS"] = ssh_pass', backend_src)
        self.assertIn('env["AD_JOIN_PASS"] = ad_pass', backend_src)

    def test_optional_cockpit_addons_cli(self) -> None:
        """linux-ad-gpo-addon lists, enables, disables optional Cockpit addons and rejects core/unknown names."""
        script = REPO_ROOT / "server" / "scripts" / "addon-ctl.sh"
        with tempfile.TemporaryDirectory() as td:
            addons_dir = Path(td) / "addons"
            cockpit_dir = Path(td) / "cockpit"
            (addons_dir / "gpo-wizard").mkdir(parents=True)
            (addons_dir / "client-deploy").mkdir(parents=True)
            (cockpit_dir / "plasma-gpo").mkdir(parents=True)
            env = {
                **os.environ,
                "LINUX_AD_GPO_ADDONS_DIR": str(addons_dir),
                "LINUX_AD_GPO_COCKPIT_DIR": str(cockpit_dir),
            }

            r_list = subprocess.run(["bash", str(script), "list"], capture_output=True, text=True, env=env, check=True)
            items = {i["id"]: i for i in json.loads(r_list.stdout)}
            self.assertEqual(set(items.keys()), {"gpo-wizard", "client-deploy", "server-ops"})
            self.assertTrue(items["gpo-wizard"]["available"])
            self.assertFalse(items["gpo-wizard"]["enabled"])

            r_en = subprocess.run(["bash", str(script), "enable", "gpo-wizard"], capture_output=True, text=True, env=env, check=True)
            self.assertTrue(json.loads(r_en.stdout)["enabled"])
            self.assertTrue((cockpit_dir / "gpo-wizard").is_symlink())

            r_dis = subprocess.run(["bash", str(script), "disable", "gpo-wizard"], capture_output=True, text=True, env=env, check=True)
            self.assertFalse(json.loads(r_dis.stdout)["enabled"])
            self.assertFalse((cockpit_dir / "gpo-wizard").exists())

            # Core plugins and unknown addons must be rejected (exit 2) without touching core
            r_bad = subprocess.run(["bash", str(script), "disable", "plasma-gpo"], capture_output=True, text=True, env=env, check=False)
            self.assertEqual(r_bad.returncode, 2)
            self.assertTrue((cockpit_dir / "plasma-gpo").is_dir())

    def test_plasma_gpo_addon_toggles_and_ext_manager_cli(self) -> None:
        """plasma-gpo toggles optional addons safely, and ext_manager validates Contract v1 lifecycle."""
        mod = _load_module("plasma_gpo_addons_test", REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "backend.py")
        from server.api import ext_manager as ext_mod
        with tempfile.TemporaryDirectory() as td:
            addons_dir = Path(td) / "addons"
            cockpit_dir = Path(td) / "cockpit"
            (addons_dir / "gpo-wizard").mkdir(parents=True)
            (addons_dir / "client-deploy").mkdir(parents=True)
            mod.ADDONS_ROOT = str(addons_dir)
            mod.COCKPIT_ROOT = str(cockpit_dir)
            mod.AUDIT_LOG = str(Path(td) / "audit.jsonl")

            res_en = mod.set_addon_enabled("client-deploy", True)
            self.assertTrue(res_en["ok"])
            self.assertTrue((cockpit_dir / "client-deploy").is_symlink())
            res_dis = mod.set_addon_enabled("client-deploy", False)
            self.assertTrue(res_dis["ok"])
            self.assertFalse((cockpit_dir / "client-deploy").exists())
            self.assertFalse(mod.set_addon_enabled("plasma-gpo", False)["ok"])

            # Contract v1 ext_manager discovery & safe uninstaller path checks
            ext_dir = Path(td) / "extensions.d"
            opt_dir = Path(td) / "opt"
            ext_dir.mkdir()
            (opt_dir / "demo-ext" / "server").mkdir(parents=True)
            uninst = opt_dir / "demo-ext" / "server" / "uninstall.sh"
            uninst.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            uninst.chmod(0o755)
            # Traversal attempt must be rejected
            (ext_dir / "demo-ext.json").write_text(json.dumps({
                "id": "demo-ext",
                "name": "Demo Extension",
                "version": "1.2.3",
                "contract_version": "1.0",
                "ui_url": "https://127.0.0.1:9443",
                "uninstall_script": "/etc/passwd",
                "wizard_presets": [{"id": "p1", "scope": "user", "rules": {"disable_doh": True}}],
            }), encoding="utf-8")
            items = ext_mod.load_manifests(ext_dir, opt_root=opt_dir, require_root_owner=False)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["wizard_presets"], 1)
            # Falls back from rejected /etc/passwd to safe /opt/demo-ext/server/uninstall.sh
            self.assertEqual(items[0]["uninstall_script"], str(uninst.resolve()))

            # CLI wrapper list --json works cleanly
            wrapper = REPO_ROOT / "server" / "scripts" / "ext-ctl.sh"
            env = {
                **os.environ,
                "LINUX_AD_GPO_SERVER_DIR": str(REPO_ROOT / "server"),
                "LINUX_AD_GPO_EXTENSIONS_DIR": str(ext_dir),
                "LINUX_AD_GPO_OPT_ROOT": str(opt_dir),
            }
            r = subprocess.run(["bash", str(wrapper), "list", "--json"], capture_output=True, text=True, env=env, check=True)
            parsed = json.loads(r.stdout)
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["extensions"][0]["id"], "demo-ext")

    def test_r24_regional_sanitization_and_gdm_preservation(self) -> None:
        """R-24: never persist (unset), preserve workstation regional defaults, respect GDM, systemd XDG generator."""
        # 1. ServerConfig sanitizes legacy "(unset)" / "n/a" values from server.conf
        sys.path.insert(0, str(REPO_ROOT))
        from server.api.config import ServerConfig

        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "server.conf"
            conf.write_text(
                'DOMAIN="ad.example.internal"\n'
                'LOCALE="(unset)"\n'
                'TIMEZONE="n/a"\n'
                'KEYMAP_CONSOLE="(unset)"\n'
                'KEYMAP_X11="(unset)"\n',
                encoding="utf-8",
            )
            cfg = ServerConfig.from_file(conf)
            self.assertEqual(cfg.locale, "en_US.UTF-8")
            self.assertEqual(cfg.timezone, "UTC")
            self.assertEqual(cfg.keymap_console, "us")
            self.assertEqual(cfg.keymap_x11, "us")

        # 2. server/install.sh _sanitize_regional strips "(unset)" / "n/a"
        install_sh = (REPO_ROOT / "server" / "install.sh").read_text(encoding="utf-8")
        self.assertIn("_sanitize_regional()", install_sh)
        self.assertIn('"(unset)"', install_sh)

        # 3. 01-base-sddm.sh renders valid bash, preserves regional by default (NTP only), and respects GDM
        render_cmd = (
            f'source "{REPO_ROOT / "client" / "lib" / "01-base-sddm.sh"}"; '
            'DOMAIN="ad.example.internal" SERVER_IP="10.10.0.10" KEYMAP_X11="(unset)" payload_base_sddm'
        )
        rendered = subprocess.run(["bash", "-c", render_cmd], capture_output=True, text=True, check=True).stdout
        subprocess.run(["bash", "-n"], input=rendered, text=True, check=True)
        self.assertIn('OVERRIDE_REGIONAL="0"', rendered)
        self.assertIn('timedatectl set-ntp true', rendered)
        self.assertIn('if [ "${OVERRIDE_REGIONAL:-0}" = "1" ]; then', rendered)
        self.assertIn('if [ "$_has_gdm" = "1" ] && [ "$_has_plasma" = "0" ]; then', rendered)
        self.assertIn('if [ "$_use_sddm" = "1" ]; then', rendered)
        self.assertIn('/etc/dconf/db/gdm.d/00-linux-ad-gpo', rendered)
        self.assertIn('disable-user-list=true', rendered)

        # 4. 02-gpo-agent.sh installs systemd user-environment-generator for GNOME Wayland XDG_DATA_DIRS
        agent_sh = (REPO_ROOT / "client" / "lib" / "02-gpo-agent.sh").read_text(encoding="utf-8")
        self.assertIn("/etc/systemd/user-environment-generators/90-linux-ad-gpo-xdg", agent_sh)

    def test_r25_client_deploy_probe_uses_stdin_python_no_shell_quoting(self) -> None:
        """R-25: probe_host pipes PROBE_REMOTE_PY over stdin to `python3 -` with zero shell quoting."""
        from unittest import mock

        mod = _load_module("client_deploy_backend_r25", REPO_ROOT / "server" / "cockpit" / "client-deploy" / "backend.py")
        # 1. Execute PROBE_REMOTE_PY directly via `python3 -` stdin to confirm valid syntax and JSON output
        local_run = subprocess.run(
            [sys.executable, "-"],
            input=mod.PROBE_REMOTE_PY,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        local_info = json.loads(local_run.stdout.strip().splitlines()[-1])
        for key in ("hostname", "distro", "installed", "agent_version", "timer", "ad_joined"):
            self.assertIn(key, local_info)

        # 2. Verify probe_host passes `python3 -` as remote cmd and PROBE_REMOTE_PY via stdin
        fake_res = subprocess.CompletedProcess(
            args=["ssh"],
            returncode=0,
            stdout=json.dumps({
                "hostname": "V2-ARCH",
                "distro": "Arch Linux",
                "installed": True,
                "agent_version": "2.1.1",
                "timer": "active",
                "ad_joined": True,
            }) + "\n",
            stderr="",
        )
        with mock.patch.object(mod.shutil, "which", return_value="/usr/bin/sshpass"), \
             mock.patch.object(mod.subprocess, "run", return_value=fake_res) as m_run:
            out = mod.probe_host({"host": "10.10.0.114", "ssh_user": "estudiante", "ssh_pass": "secret"})

        self.assertTrue(out["ok"])
        self.assertEqual(out["probe"]["hostname"], "V2-ARCH")
        self.assertEqual(out["probe"]["ad_joined"], True)
        called_cmd = m_run.call_args[0][0]
        self.assertEqual(called_cmd[-1], "python3 -")
        self.assertIn("-T", called_cmd)
        self.assertEqual(m_run.call_args.kwargs.get("input"), mod.PROBE_REMOTE_PY)

        # 3. Key-only deployment service account contract (ssh-runner.sh + client-deploy)
        ssh_runner = (REPO_ROOT / "client" / "lib" / "ssh-runner.sh").read_text(encoding="utf-8")
        self.assertIn('DEPLOY_SVC_USER="${DEPLOY_SVC_USER:-linux-ad-gpo-deploy}"', ssh_runner)
        self.assertIn('usermod -p "*"', ssh_runner)
        self.assertIn("visudo -cf", ssh_runner)
        self.assertIn("/etc/sudoers.d/40-linux-ad-gpo-deploy", ssh_runner)
        self.assertIn("sudo -n ", ssh_runner)

    def test_r26_cockpit_patternfly6_light_dark_theme_sync(self) -> None:
        """R-26: all 4 Cockpit plugins use PatternFly 6 Light/Dark tokens and sync via shell:style."""
        for plugin in ("ad-directory", "plasma-gpo", "gpo-wizard", "client-deploy"):
            pdir = REPO_ROOT / "server" / "cockpit" / plugin
            css = (pdir / "style.css").read_text(encoding="utf-8")
            js = (pdir / "app.js").read_text(encoding="utf-8")
            html = (pdir / "index.html").read_text(encoding="utf-8")

            # PF6 Light default + .pf-v6-theme-dark tokens, zero GitHub-dark hardcodes
            self.assertIn("--bg: #f2f2f2;", css, plugin)
            self.assertIn(":root.pf-v6-theme-dark", css, plugin)
            self.assertIn("--bg: #151515;", css, plugin)
            self.assertIn("RedHatText", css, plugin)
            for legacy_hex in ("#0f1419", "#161d26", "#0d1218", "#10161e", "#212c38"):
                self.assertNotIn(legacy_hex, css, f"{plugin} still has legacy {legacy_hex}")

            # Live theme sync in external app.js (CSP-safe: no inline <script> in index.html)
            self.assertIn('localStorage.getItem("shell:style")', js, plugin)
            self.assertIn('"pf-v6-theme-dark"', js, plugin)
            self.assertIn('addEventListener("storage"', js, plugin)
            self.assertIn("prefers-color-scheme: dark", js, plugin)
            self.assertNotIn("<script>", html, f"{plugin} index.html must not use inline <script> (Cockpit CSP)")

    def test_plasma_gpo_sudo_groups_sanitizer_and_machine_guard(self) -> None:
        """plasma-gpo sanitizes sudo_groups safely and strips them from user-scope GPOs."""
        mod = _load_module("plasma_gpo_sudo_test", REPO_ROOT / "server" / "cockpit" / "plasma-gpo" / "backend.py")
        cleaned = mod._sanitize_sudo_groups([
            "Domain Admins",
            {"group": "domain admins", "nopasswd": True},  # case-insensitive duplicate ignored
            {"group": "IT-Support", "nopasswd": True},
            {"group": "bad\nroot ALL=ALL", "nopasswd": True},
            {"group": "bad;cmd", "nopasswd": False},
        ])
        self.assertEqual(cleaned, [
            {"group": "Domain Admins", "nopasswd": False},
            {"group": "IT-Support", "nopasswd": True},
        ])
        with tempfile.TemporaryDirectory() as td:
            mod.POLICIES_DIR = td
            mod.AUDIT_LOG = str(Path(td) / "audit.jsonl")
            mod.save_gpo(json.dumps({
                "id": "u-test",
                "name": "User Test",
                "scope": "user",
                "rules": {"sudo_groups_enabled": True, "sudo_groups": [{"group": "Domain Admins", "nopasswd": False}]},
            }))
            saved = json.loads((Path(td) / "u-test.json").read_text(encoding="utf-8"))
            self.assertNotIn("sudo_groups", saved["rules"])
            self.assertNotIn("sudo_groups_enabled", saved["rules"])

    def test_client_deploy_lan_discovery_and_contract_v1_ext_hook(self) -> None:
        """client-deploy LAN discovery orders unmanaged hosts first and validates Contract v1 client_deploy scripts."""
        import ipaddress

        mod = _load_module("client_deploy_lan_ext", REPO_ROOT / "server" / "cockpit" / "client-deploy" / "backend.py")
        # 1. LAN discovery puts new/unmanaged hosts before known hosts
        def fake_probe(ip_s: str):
            if ip_s in ("10.10.0.114", "10.10.0.199"):
                return (ip_s, "SSH-2.0-OpenSSH_9.9")
            return None

        res = mod.discover_lan_hosts(
            known_ips={"10.10.0.114": "V2-ARCH"},
            networks=[ipaddress.IPv4Network("10.10.0.0/29")],
            local_ips={"10.10.0.10"},
            probe_fn=fake_probe,
        )
        # /29 only contains .1..6, test /24 mock range explicitly:
        res2 = mod.discover_lan_hosts(
            known_ips={"10.10.0.114": "V2-ARCH"},
            networks=[ipaddress.IPv4Network("10.10.0.0/24")],
            local_ips={"10.10.0.10"},
            probe_fn=fake_probe,
        )
        self.assertTrue(res["ok"])
        self.assertEqual([h["ip"] for h in res2["hosts"]], ["10.10.0.199", "10.10.0.114"])
        self.assertFalse(res2["hosts"][0]["known"])
        self.assertTrue(res2["hosts"][1]["known"])

        # 2. Contract v1 extension client_deploy discovery rejects traversal & non-executable scripts
        with tempfile.TemporaryDirectory() as td:
            ext_dir = Path(td) / "extensions.d"
            opt_root = Path(td) / "opt"
            ext_dir.mkdir()
            good_script = opt_root / "sample-ext" / "client" / "deploy.sh"
            good_script.parent.mkdir(parents=True)
            good_script.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            good_script.chmod(0o755)
            (ext_dir / "sample-ext.json").write_text(json.dumps({
                "id": "sample-ext",
                "name": "Sample Ext",
                "version": "1.0.0",
                "client_deploy": {"script": str(good_script), "label": {"en": "Install Sample", "es": "Instalar Sample"}},
            }), encoding="utf-8")
            (ext_dir / "evil-ext.json").write_text(json.dumps({
                "id": "evil-ext",
                "name": "Evil",
                "client_deploy": {"script": "/bin/sh"},
            }), encoding="utf-8")

            found = mod.discover_extension_deployers(extensions_dir=ext_dir, opt_root=opt_root, require_root_owner=False)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["id"], "sample-ext")
            self.assertEqual(found[0]["label"]["es"], "Instalar Sample")

    def test_ad_directory_thumbnail_photo_validation_and_ldif(self) -> None:
        import base64

        mod = _load_module("ad_dir_photo_backend", REPO_ROOT / "server/cockpit/ad-directory/backend.py")
        jpeg_bytes = b"\xff\xd8\xff\xe0" + b"JPEG_TEST_PAYLOAD" * 10
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        self.assertEqual(mod.validate_photo_b64(f"data:image/jpeg;base64,{b64}"), jpeg_bytes)

        # Reject non-image data and >100 KB payload
        with self.assertRaises(ValueError):
            mod.validate_photo_b64(base64.b64encode(b"not-an-image").decode("ascii"))
        with self.assertRaises(ValueError):
            mod.validate_photo_b64(base64.b64encode(b"\xff\xd8\xff\xe0" + b"X" * 100_005).decode("ascii"))

        # Folded LDIF binary decoding preserves raw JPEG bytes without UTF-8 corruption
        ldif = (
            "dn: CN=Jane Doe,OU=Users,DC=ad,DC=example,DC=internal\n"
            f"thumbnailPhoto:: {b64[:30]}\n"
            f" {b64[30:90]}\n"
            f" {b64[90:]}\n\n"
        )
        self.assertEqual(mod.parse_ldif_binary(ldif, "thumbnailPhoto"), jpeg_bytes)

    def test_ad_directory_remove_inventory_files_case_insensitive(self) -> None:
        mod = _load_module("ad_dir_inv_backend", REPO_ROOT / "server/cockpit/ad-directory/backend.py")
        with tempfile.TemporaryDirectory() as tmp:
            inv = Path(tmp)
            (inv / "WKST-01.json").write_text("{}", encoding="utf-8")
            (inv / "wkst-02.json").write_text("{}", encoding="utf-8")
            (inv / "WKST-01.txt").write_text("keep", encoding="utf-8")

            removed = mod.remove_inventory_files("wkst-01$", inventory_dir=inv)
            self.assertEqual(removed, ["WKST-01.json"])
            self.assertFalse((inv / "WKST-01.json").exists())
            self.assertTrue((inv / "wkst-02.json").exists())
            self.assertTrue((inv / "WKST-01.txt").exists())

    def test_client_deploy_host_key_mismatch_and_forget(self) -> None:
        import subprocess
        from unittest import mock

        mod = _load_module("client_deploy_kh_backend", REPO_ROOT / "server/cockpit/client-deploy/backend.py")
        self.assertTrue(mod.is_host_key_mismatch("WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!"))
        self.assertTrue(mod.is_host_key_mismatch("Host key verification failed."))
        self.assertFalse(mod.is_host_key_mismatch("Permission denied (publickey)."))

        with tempfile.TemporaryDirectory() as tmp:
            kh = Path(tmp) / "known_hosts"
            kh.write_text("10.10.0.123 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA\n", encoding="utf-8")
            calls = []

            def fake_run(cmd, **_kwargs):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout=f"# Host 10.10.0.123 found: line 1\n{kh} updated.\n", stderr="")

            with mock.patch.object(mod.CORE, "audit_record"):
                res = mod.forget_known_host({"host": "10.10.0.123"}, known_hosts=kh, runner=fake_run)
            self.assertTrue(res["ok"])
            self.assertTrue(res["removed"])
            self.assertEqual(calls, [["ssh-keygen", "-f", str(kh), "-R", "10.10.0.123"]])

            with self.assertRaises(ValueError):
                mod.forget_known_host({"host": "10.10.0.123; rm -rf /"}, known_hosts=kh, runner=fake_run)

    def test_add_file_server_dry_run_copy_shares(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "server.conf"
            conf.write_text("DOMAIN=example.internal\nREALM=EXAMPLE.INTERNAL\nSERVER_IP=10.10.0.10\nDC_HOSTNAME=dc01\n", encoding="utf-8")
            env = {"PATH": "/usr/bin:/bin", "LINUX_AD_GPO_CONF": str(conf)}
            res = subprocess.run(
                ["bash", str(REPO_ROOT / "server/scripts/add-file-server.sh"), "--host", "10.10.0.20", "--hostname", "files01", "--dry-run", "--copy-shares"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("Copy existing shares from dc01 -> files01.example.internal", res.stdout)
            self.assertIn("never deletes source", res.stdout)

    def test_server_ops_backend_forwards_copy_shares(self) -> None:
        import io
        import json
        from unittest import mock

        mod = _load_module("server_ops_backend_cs", REPO_ROOT / "server/cockpit/server-ops/backend.py")
        captured = []

        def fake_cmd_run(cmd, **_kwargs):
            captured.append(cmd)
            return 0

        payload = {
            "role": "fileserver",
            "ip": "10.10.0.20",
            "hostname": "files01",
            "ssh_user": "admin",
            "ad_user": "Administrator",
            "dry_run": True,
            "copy_shares": True,
        }
        with mock.patch.object(mod, "cmd_run", side_effect=fake_cmd_run), \
                mock.patch("sys.argv", ["backend.py", "provision"]), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))):
            rc = mod.main()
        self.assertEqual(rc, 0)
        self.assertIn("--copy-shares", captured[0])

        captured.clear()
        payload["copy_shares"] = False
        with mock.patch.object(mod, "cmd_run", side_effect=fake_cmd_run), \
                mock.patch("sys.argv", ["backend.py", "provision"]), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))):
            rc = mod.main()
        self.assertEqual(rc, 0)
        self.assertNotIn("--copy-shares", captured[0])

    def test_add_replica_dc_dry_run_and_server_ops_role(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "server.conf"
            conf.write_text('DOMAIN=example.internal\nREALM=EXAMPLE.INTERNAL\nSERVER_IP=10.10.0.10\nDC_HOSTNAME=dc01\nDC_ROLE="replica"\n', encoding="utf-8")
            env = {"PATH": "/usr/bin:/bin", "LINUX_AD_GPO_CONF": str(conf)}
            res = subprocess.run(
                ["bash", str(REPO_ROOT / "server/scripts/add-replica-dc.sh"), "--host", "10.10.0.11", "--hostname", "dc02", "--dry-run"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("standby linux-ad-gpo-api", res.stdout)
            self.assertIn("replica TLS cert", res.stdout)

            mod = _load_module("server_ops_backend_role", REPO_ROOT / "server/cockpit/server-ops/backend.py")
            self.assertEqual(mod._read_dc_role(conf), "replica")
            mod._set_dc_role_primary(conf)
            self.assertEqual(mod._read_dc_role(conf), "primary")

    def test_server_ops_topology_ldif_and_fileserver_filter(self) -> None:
        mod = _load_module("server_ops_backend_topo", REPO_ROOT / "server/cockpit/server-ops/backend.py")
        sample = (
            "dn: CN=DC01,OU=Domain Controllers,DC=example,DC=internal\n"
            "cn: DC01\n"
            "dNSHostName: dc01.example.internal\n"
            "userAccountControl: 532480\n"
            "distinguishedName: CN=DC01,OU=Domain Controllers,DC=example,DC=internal\n\n"
            "dn: CN=FS01,CN=Computers,DC=example,DC=internal\n"
            "cn: FS01\n"
            "dNSHostName: fs01.example.internal\n"
            "userAccountControl: 4096\n"
            "distinguishedName: CN=FS01,CN=Computers,DC=example,DC=internal\n\n"
            "dn: CN=WIN-PC01,OU=Workstations,DC=example,DC=internal\n"
            "cn: WIN-PC01\n"
            "operatingSystem: Windows 10 Pro\n"
            "distinguishedName: CN=WIN-PC01,OU=Workstations,DC=example,DC=internal\n\n"
            "dn: CN=V2-ARCH,CN=Computers,DC=example,DC=internal\n"
            "cn: V2-ARCH\n"
            "dNSHostName: v2-arch.example.internal\n"
            "userAccountControl: 4096\n"
            "distinguishedName: CN=V2-ARCH,CN=Computers,DC=example,DC=internal\n"
        )
        entries = mod._parse_ldif_computers(sample)
        self.assertEqual(len(entries), 4)
        self.assertFalse(mod._is_fileserver_entry(entries[0]))
        self.assertTrue(mod._is_fileserver_entry(entries[1]))
        self.assertFalse(mod._is_fileserver_entry(entries[2]))
        self.assertFalse(mod._is_fileserver_entry(entries[3]))
        self.assertFalse(mod._is_fileserver_entry(entries[1], workstation_hosts={"FS01"}))


if __name__ == "__main__":
    unittest.main()
