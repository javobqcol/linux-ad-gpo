# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the linux-ad-gpo workstation agent and all 5 Contract v1 client hooks."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_DIR = REPO_ROOT / "client"
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from agent.api_client import CoreApiClient  # noqa: E402
from agent.browsers import apply_browser_policies, merge_firefox_dropins  # noqa: E402
from agent.config import AgentConfig  # noqa: E402
from agent.flatpak_worker import compute_flatpak_plan, write_flatpak_desired_if_changed  # noqa: E402
from agent.inventory_report import (  # noqa: E402
    MAX_SNIPPET_BYTES,
    build_inventory_payload,
    collect_extension_snippets,
    detect_sddm_hw_state,
)
from agent.kiosk import sync_kde_kiosk_and_guards  # noqa: E402
from agent.sync import enforce_host_quarantine, run_check_usb  # noqa: E402
from agent.system_rules import apply_sddm_theme_style  # noqa: E402


class TestClientAgentHooks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cfg = AgentConfig(
            api_urls=["http://127.0.0.1:1"],
            domain="ad.example.internal",
            realm="AD.EXAMPLE.INTERNAL",
            ca_cert=str(self.base / "ca.pem"),
            token_file=str(self.base / "agent.token"),
            run_dir=str(self.base / "run"),
            cache_dir=str(self.base / "cache"),
            backgrounds_dir=str(self.base / "backgrounds"),
            chrome_policy_dirs=[str(self.base / "chrome")],
            firefox_policy_dirs=[str(self.base / "firefox" / "policies")],
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_kiosk_guards_and_extension_isolation(self) -> None:
        """Core writes *.core guards and never deletes an extension's guard file."""
        uid, gid, user = 20001, 20001, "jdoe"
        # Simulate an extension owning a separate guard file
        ext_guard = self.cfg.guards_base / user / "konsole.sample-ext"
        ext_guard.parent.mkdir(parents=True, exist_ok=True)
        ext_guard.write_text("Blocked by sample extension\n", encoding="utf-8")

        rules_on = {
            "kiosk_unlocked_desktop": True,
            "kcm_networkmanagement": True,
            "screen_lock_autolock": True,
            "screen_lock_timeout_minutes": 15,
            "block_terminal_apps": True,
            "disable_discover": True,
            "block_systemsettings": True,
            "block_usb_storage": True,
            "logon_scripts": [{"name": "mount-env", "code": "echo hello", "enabled": True}],
        }
        res = sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user, rules=rules_on, pam_mode=False, rules_hash="h1"
        )
        self.assertTrue(res["kdeglobals"])
        self.assertTrue(res["block_terminal"])

        kdeglobals = (self.cfg.xdg_base / user / "kdeglobals").read_text(encoding="utf-8")
        self.assertIn("plasma/plasmashell/unlockedDesktop[$i]=false", kdeglobals)
        self.assertIn("kcm_networkmanagement[$i]=false", kdeglobals)

        lockrc = (self.cfg.xdg_base / user / "kscreenlockerrc").read_text(encoding="utf-8")
        self.assertIn("Timeout[$i]=15", lockrc)

        # Core guards exist alongside extension guard
        self.assertTrue((self.cfg.guards_base / user / "konsole.core").is_file())
        self.assertTrue((self.cfg.guards_base / user / "plasma-discover.core").is_file())
        self.assertTrue((self.cfg.guards_base / user / "systemsettings.core").is_file())
        self.assertTrue(ext_guard.is_file())

        # Logon script materialized with shebang
        script = self.cfg.xdg_base / user / "logon-scripts" / "mount-env.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(script.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash\n"))

        # USB state written & checked by Polkit helper
        fake_pw = mock.Mock(pw_uid=uid, pw_gid=gid, pw_dir=str(self.base / "home" / user))
        with mock.patch("agent.sync.pwd.getpwnam", return_value=fake_pw):
            self.assertEqual(run_check_usb(self.cfg, user), 1)

        # Revert all core rules -> core guards/overlays removed, extension guard PRESERVED
        sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user, rules={}, pam_mode=False, rules_hash="h2"
        )
        self.assertFalse((self.cfg.xdg_base / user / "kdeglobals").exists())
        self.assertFalse((self.cfg.guards_base / user / "konsole.core").exists())
        self.assertTrue(ext_guard.is_file(), "Core must never delete extension guard files")
        self.assertFalse(script.exists())
        with mock.patch("agent.sync.pwd.getpwnam", return_value=fake_pw):
            self.assertEqual(run_check_usb(self.cfg, user), 0)

    def test_firefox_dropin_merge_and_extension_revert(self) -> None:
        """Contract v1 Hook #2: 20-<ext>.json overrides 10-core.json and cleanly reverts."""
        rules = {
            "block_incognito": True,
            "browser_url_blocklist": True,
            "browser_url_blocklist_list": "social.example.com",
            "browser_url_allowlist_list": "docs.example.com",
        }
        chrome_pol, ff_pol = apply_browser_policies(self.cfg, rules)
        self.assertEqual(chrome_pol["IncognitoModeAvailability"], 1)
        self.assertEqual(chrome_pol["URLBlocklist"], ["social.example.com"])
        self.assertTrue((Path(self.cfg.chrome_policy_dirs[0]) / "10-linux-ad-gpo.json").is_file())
        self.assertTrue(ff_pol["DisablePrivateBrowsing"])
        self.assertEqual(ff_pol["WebsiteFilter"]["Block"], ["*://*.social.example.com/*"])

        # Extension adds a temporary stricter WebsiteFilter in 20-sample-ext.json
        ext_dropin = self.cfg.firefox_dropin_dir / "20-sample-ext.json"
        ext_dropin.write_text(
            json.dumps({"policies": {"WebsiteFilter": {"Block": ["<all_urls>"], "Exceptions": ["*://*.exam.internal/*"]}}}),
            encoding="utf-8",
        )
        merged = merge_firefox_dropins(self.cfg.firefox_dropin_dir, self.cfg.firefox_policy_dirs)
        self.assertTrue(merged["DisablePrivateBrowsing"])
        self.assertEqual(merged["WebsiteFilter"]["Block"], ["<all_urls>"])

        # Extension clears its override -> core WebsiteFilter returns untouched
        ext_dropin.write_text("{}\n", encoding="utf-8")
        merged_after = merge_firefox_dropins(self.cfg.firefox_dropin_dir, self.cfg.firefox_policy_dirs)
        self.assertEqual(merged_after["WebsiteFilter"]["Block"], ["*://*.social.example.com/*"])

        # Default AgentConfig includes Chrome, Chromium, Brave, Edge, Firefox, ESR, and LibreWolf
        defaults = AgentConfig()
        self.assertIn("/etc/brave/policies/managed", defaults.chrome_policy_dirs)
        self.assertIn("/etc/opt/edge/policies/managed", defaults.chrome_policy_dirs)
        self.assertIn("/etc/librewolf/policies", defaults.firefox_policy_dirs)

    def test_flatpak_planner_and_hash_trigger(self) -> None:
        """Pure Flatpak planner supports install/absent/unset and rejects invalid IDs."""
        desired = [
            {"id": "org.mozilla.firefox", "state": "install"},
            {"id": "org.gimp.GIMP", "state": "install"},
            {"id": "org.videolan.VLC", "state": "absent"},
            {"id": "org.libreoffice.LibreOffice", "state": "unset"},
            {"id": "bad;rm -rf /", "state": "install"},
        ]
        installed = {"org.mozilla.firefox", "org.videolan.VLC"}
        plan = compute_flatpak_plan(desired, installed)
        self.assertEqual(plan["install"], ["org.gimp.GIMP"])
        self.assertEqual(plan["remove"], ["org.videolan.VLC"])

        rules = {"flatpak_enabled": True, "flatpak_apps": desired}
        self.assertTrue(write_flatpak_desired_if_changed(self.cfg, rules))
        # Second call with identical spec returns False (no redundant worker trigger)
        self.assertFalse(write_flatpak_desired_if_changed(self.cfg, rules))
        # Changing desired list flips hash and returns True
        rules2 = {"flatpak_enabled": True, "flatpak_apps": [{"id": "org.gimp.GIMP", "state": "absent"}]}
        self.assertTrue(write_flatpak_desired_if_changed(self.cfg, rules2))

    def test_inventory_extension_snippets(self) -> None:
        """Contract v1 Hook #5: collects valid JSON snippets <= 16 KiB and ignores malformed/oversized."""
        inv_dir = self.cfg.inventory_dropin_dir
        inv_dir.mkdir(parents=True, exist_ok=True)
        (inv_dir / "sample-ext.json").write_text(json.dumps({"status": "ready", "version": "1.0"}), encoding="utf-8")
        (inv_dir / "broken.json").write_text("{not valid json", encoding="utf-8")
        (inv_dir / "huge.json").write_text(json.dumps({"blob": "A" * (MAX_SNIPPET_BYTES + 100)}), encoding="utf-8")

        snippets = collect_extension_snippets(inv_dir)
        self.assertIn("sample-ext", snippets)
        self.assertEqual(snippets["sample-ext"]["status"], "ready")
        self.assertNotIn("broken", snippets)
        self.assertNotIn("huge", snippets)

        payload = build_inventory_payload(
            self.cfg, active_user="jdoe", policies=["Baseline"], rules_hash="abc", ok=True
        )
        self.assertEqual(payload["active_user"], "jdoe")
        self.assertEqual(payload["extensions"]["sample-ext"]["version"], "1.0")

    def test_api_client_offline_cache_fallback(self) -> None:
        """When Core API is unreachable, CoreApiClient falls back to local offline GPO cache."""
        client = CoreApiClient(self.cfg)
        sample_gpo = {"ok": True, "policies": ["Workstations"], "rules": {"block_incognito": True}, "rules_hash": "xyz"}
        client.save_offline_cache("jdoe", sample_gpo)

        # Ensure urlopen raises immediately without network wait
        with mock.patch("agent.api_client.urlopen", side_effect=OSError("connection refused")):
            data, err = client.fetch_gpo("WKST-01", "jdoe", timeout=0.5)
        self.assertIsNotNone(data)
        assert data is not None
        self.assertTrue(data.get("from_cache"))
        self.assertTrue(data["rules"]["block_incognito"])
        self.assertIn("offline_cache", err)

    def test_host_quarantine_kicks_domain_users_and_wipes_sssd_cache(self) -> None:
        """Quarantine kicks UID>=10000 sessions, wipes SSSD cache_*.ldb, and preserves local admins."""
        sss_dir = self.base / "sss_db"
        sss_dir.mkdir(parents=True, exist_ok=True)
        cache_ldb = sss_dir / "cache_ad.example.internal.ldb"
        cache_ldb.write_bytes(b"fake-sssd-cache")
        gpo_cache = Path(self.cfg.cache_dir) / "gpo-alice.json"
        gpo_cache.parent.mkdir(parents=True, exist_ok=True)
        gpo_cache.write_text('{"ok": true}\n', encoding="utf-8")

        with mock.patch("agent.sync.list_domain_session_uids", return_value=[464201105]), \
             mock.patch("agent.sync.subprocess.run") as m_run:
            res1 = enforce_host_quarantine(self.cfg, sss_db_dir=sss_dir)
            self.assertEqual(res1["kicked_uids"], [464201105])
            self.assertEqual(res1["wiped_sss_cache"], ["cache_ad.example.internal.ldb"])
            self.assertTrue(res1["first_enforcement"])
            self.assertFalse(cache_ldb.exists())
            self.assertFalse(gpo_cache.exists())
            # Second call is idempotent (does not restart SSSD again)
            m_run.reset_mock()
            res2 = enforce_host_quarantine(self.cfg, sss_db_dir=sss_dir)
            self.assertFalse(res2["first_enforcement"])
            self.assertEqual(res2["wiped_sss_cache"], [])
            # Only terminate-user was called on second pass, not systemctl stop/start sssd
            called_cmds = [c.args[0] for c in m_run.call_args_list]
            self.assertEqual(called_cmds, [["loginctl", "terminate-user", "464201105"]])

    def test_sddm_theme_style_override_apply_and_revert(self) -> None:
        """GPO sddm_theme_style writes theme.conf.user, is idempotent, and reverts to deploy default."""
        theme_dir = self.base / "sddm-theme"
        # Theme not installed -> no-op
        self.assertFalse(apply_sddm_theme_style(theme_dir, "light"))
        self.assertFalse((theme_dir / "theme.conf.user").exists())

        theme_dir.mkdir()
        base_conf = "[General]\nthemeStyle=dark\nbackground=/x.jpg\n"
        (theme_dir / "theme.conf").write_text(base_conf, encoding="utf-8")
        override = theme_dir / "theme.conf.user"

        self.assertTrue(apply_sddm_theme_style(theme_dir, "Light"))
        self.assertIn("themeStyle=light", override.read_text(encoding="utf-8"))
        self.assertEqual(oct(override.stat().st_mode & 0o777), "0o644")
        self.assertFalse(apply_sddm_theme_style(theme_dir, "light"))  # idempotent
        self.assertTrue(apply_sddm_theme_style(theme_dir, "split"))
        self.assertIn("themeStyle=split", override.read_text(encoding="utf-8"))

        # Unknown value / not configured -> override removed, deploy default untouched
        self.assertTrue(apply_sddm_theme_style(theme_dir, "neon"))
        self.assertFalse(override.exists())
        self.assertFalse(apply_sddm_theme_style(theme_dir, None))
        self.assertEqual((theme_dir / "theme.conf").read_text(encoding="utf-8"), base_conf)

    def test_sddm_hw_state_detection_desktop_laptop_offline(self) -> None:
        """Detects ethernet, wifi+battery charging, and offline states for SDDM greeter."""
        net_dir = self.base / "sys_net"
        pwr_dir = self.base / "sys_pwr"
        net_dir.mkdir()
        pwr_dir.mkdir()

        # Offline when no active interfaces
        st_off = detect_sddm_hw_state(net_dir, pwr_dir)
        self.assertEqual(st_off["net_type"], "offline")
        self.assertFalse(st_off["has_battery"])

        # Laptop with Wi-Fi + BAT0 charging at 74%
        wlan = net_dir / "wlan0"
        (wlan / "device").mkdir(parents=True)
        (wlan / "wireless").mkdir(parents=True)
        (wlan / "operstate").write_text("up\n", encoding="utf-8")
        bat = pwr_dir / "BAT0"
        bat.mkdir(parents=True)
        (bat / "capacity").write_text("74\n", encoding="utf-8")
        (bat / "status").write_text("Charging\n", encoding="utf-8")

        st_lap = detect_sddm_hw_state(net_dir, pwr_dir)
        self.assertEqual(st_lap["net_type"], "wifi")
        self.assertTrue(st_lap["has_battery"])
        self.assertEqual(st_lap["battery_pct"], 74)
        self.assertTrue(st_lap["battery_charging"])

        # Adding active wired ethernet takes priority over wifi
        eth = net_dir / "enp1s0"
        (eth / "device").mkdir(parents=True)
        (eth / "operstate").write_text("up\n", encoding="utf-8")
        st_eth = detect_sddm_hw_state(net_dir, pwr_dir)
        self.assertEqual(st_eth["net_type"], "ethernet")


if __name__ == "__main__":
    unittest.main()
