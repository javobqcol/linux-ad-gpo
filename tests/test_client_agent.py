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
from agent.avatar import sync_user_avatar  # noqa: E402
from agent.browsers import apply_browser_policies, merge_firefox_dropins  # noqa: E402
from agent.config import AgentConfig  # noqa: E402
from agent.flatpak_worker import compute_flatpak_plan, write_flatpak_desired_if_changed  # noqa: E402
from agent.gnome_dconf import is_gnome_present, sync_gnome_dconf  # noqa: E402
from agent.inventory_report import (  # noqa: E402
    MAX_SNIPPET_BYTES,
    build_inventory_payload,
    collect_extension_snippets,
    detect_sddm_hw_state,
)
from agent.kiosk import resolve_xdg_layer_dirs, sync_kde_kiosk_and_guards  # noqa: E402
from agent.shares import ensure_standard_file_ccache, sync_shared_resources  # noqa: E402
from agent.sync import enforce_host_quarantine, run_check_usb  # noqa: E402
from agent.system_rules import (  # noqa: E402
    apply_plasma_wallpaper,
    apply_sddm_theme_style,
    apply_system_rules,
    apply_user_system_rules_live,
    clear_legacy_lockscreen_wallpaper,
    revert_plasma_wallpaper,
    sync_sddm_wallpaper,
    sync_sudo_groups,
)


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
            "kiosk_user_switching": True,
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
        self.assertIn("action/switch_user[$i]=false", kdeglobals)
        self.assertIn("action/start_new_session[$i]=false", kdeglobals)
        self.assertIn("start_new_session[$i]=false", kdeglobals)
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

        # USB state written with 0644 (world-readable for polkitd, R-20) & checked by Polkit helper
        state_file = self.cfg.state_dir / f"{uid}.json"
        self.assertEqual(oct(state_file.stat().st_mode & 0o777), "0o644")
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

    def test_silent_krunner_and_hidden_desktop_entries(self) -> None:
        """R-12 & R-14: KRunner shortcuts are suppressed silently and Discover/Settings/KRunner .desktop entries are hidden."""
        uid, gid, user = 20002, 20002, "msmith"
        rules_on = {
            "kiosk_run_command": True,
            "disable_discover": True,
            "block_systemsettings": True,
        }
        res = sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user, rules=rules_on, pam_mode=False, rules_hash="k1"
        )
        self.assertTrue(res["block_krunner"])
        self.assertTrue(res["shortcuts_changed"])

        shortcuts = (self.cfg.xdg_base / user / "kglobalshortcutsrc").read_text(encoding="utf-8")
        self.assertIn("[services][org.kde.krunner.desktop]", shortcuts)
        self.assertIn("_launch[$i]=none\n", shortcuts)
        self.assertIn("RunClipboard[$i]=none\n", shortcuts)

        apps_dir = self.cfg.xdg_base / user / "share" / "applications"
        krunner_desktop = (apps_dir / "org.kde.krunner.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=/bin/true", krunner_desktop)
        self.assertIn("DBusActivatable=false", krunner_desktop)
        self.assertNotIn("TryExec=/nonexistent", krunner_desktop)
        for desktop_name in ("org.kde.krunner.desktop", "org.kde.discover.desktop", "systemsettings.desktop", "org.kde.systemsettings.desktop"):
            text = (apps_dir / desktop_name).read_text(encoding="utf-8")
            self.assertIn("Hidden=true", text, desktop_name)
            self.assertIn("NoDisplay=true", text, desktop_name)

        # Live D-Bus shortcut clear + idempotency + zero-tattooing restore (Wayland & X11)
        dbus_active = {
            "_launch": [16777362, 150994993, 134217760],
            "RunClipboard": [184549425],
        }

        def _fake_dbus_run(cmd, **kwargs):
            m = mock.MagicMock(returncode=0, stdout="")
            if "allShortcutInfos" in cmd:
                m.stdout = json.dumps({
                    "type": "a(ssssssaiai)",
                    "data": [[
                        ["RunClipboard", "Run command on clipboard contents", "org.kde.krunner.desktop", "KRunner", "default", "Default Context", list(dbus_active["RunClipboard"]), [184549425]],
                        ["_launch", "KRunner", "org.kde.krunner.desktop", "KRunner", "default", "Default Context", list(dbus_active["_launch"]), [16777362, 150994993, 134217760]],
                    ]],
                })
            elif "setForeignShortcut" in cmd:
                idx = cmd.index("setForeignShortcut")
                act_name = cmd[idx + 4]
                n_keys = int(cmd[idx + 7])
                dbus_active[act_name] = [int(k) for k in cmd[idx + 8 : idx + 8 + n_keys]]
            return m

        real_exists = os.path.exists

        with mock.patch(
            "agent.kiosk.os.path.exists",
            side_effect=lambda p: True if str(p) == f"/run/user/{uid}/bus" else real_exists(p),
        ), mock.patch("agent.kiosk.subprocess.run", side_effect=_fake_dbus_run) as m_dbus:
            sync_kde_kiosk_and_guards(
                self.cfg, uid=uid, gid=gid, username=user, rules={"kiosk_run_command": True}, pam_mode=False, rules_hash="k1b"
            )
            clear_calls = [c.args[0] for c in m_dbus.call_args_list if "setForeignShortcut" in c.args[0]]
            self.assertEqual(len(clear_calls), 2)
            self.assertEqual(dbus_active["_launch"], [])
            self.assertEqual(dbus_active["RunClipboard"], [])

            # Idempotent second run does not spam D-Bus
            m_dbus.reset_mock()
            sync_kde_kiosk_and_guards(
                self.cfg, uid=uid, gid=gid, username=user, rules={"kiosk_run_command": True}, pam_mode=False, rules_hash="k1c"
            )
            self.assertFalse(any("setForeignShortcut" in c.args[0] for c in m_dbus.call_args_list))

            # Revert -> shortcuts overlay & hidden .desktop removed, D-Bus defaults restored
            m_dbus.reset_mock()
            res_off = sync_kde_kiosk_and_guards(
                self.cfg, uid=uid, gid=gid, username=user, rules={}, pam_mode=False, rules_hash="k2"
            )
            self.assertEqual(dbus_active["_launch"], [16777362, 150994993, 134217760])
            self.assertEqual(dbus_active["RunClipboard"], [184549425])

        self.assertFalse(res_off["block_krunner"])
        self.assertTrue(res_off["shortcuts_changed"])
        self.assertFalse((self.cfg.xdg_base / user / "kglobalshortcutsrc").exists())
        self.assertFalse((apps_dir / "org.kde.krunner.desktop").exists())
        self.assertFalse((apps_dir / "org.kde.discover.desktop").exists())
        self.assertFalse((apps_dir / "systemsettings.desktop").exists())
        self.assertFalse((Path(self.cfg.cache_dir) / f"krunner-shortcuts-blocked-{uid}").exists())

    def test_sddm_wallpaper_apply_and_zero_tattooing_revert(self) -> None:
        """R-04: SDDM wallpaper backs up pre-existing default or removes GPO image on disabled/unset."""
        bg_dir = Path(self.cfg.backgrounds_dir)
        bg_dir.mkdir(parents=True, exist_ok=True)
        gpo_img = bg_dir / "gpo-sddm-111111111111.jpg"
        gpo_img.write_bytes(b"GPO-IMG-1")

        # Case A: fresh workstation (no default image -> theme gradient)
        self.assertTrue(sync_sddm_wallpaper(bg_dir, enabled=True, wp_local=str(gpo_img)))
        self.assertEqual((bg_dir / "sddm-login.jpg").read_bytes(), b"GPO-IMG-1")
        self.assertFalse(sync_sddm_wallpaper(bg_dir, enabled=True, wp_local=str(gpo_img)))  # idempotent
        # Unset/disabled -> removes GPO image so theme reverts to gradient
        self.assertTrue(sync_sddm_wallpaper(bg_dir, enabled=False))
        self.assertFalse((bg_dir / "sddm-login.jpg").exists())
        self.assertFalse(gpo_img.exists())
        self.assertFalse(sync_sddm_wallpaper(bg_dir, enabled=False))  # idempotent

        # Case B: workstation had a pre-existing custom default sddm-login.jpg
        (bg_dir / "sddm-login.jpg").write_bytes(b"ORIG-DEFAULT")
        gpo_img2 = bg_dir / "gpo-sddm-222222222222.jpg"
        gpo_img2.write_bytes(b"GPO-IMG-2")
        self.assertTrue(sync_sddm_wallpaper(bg_dir, enabled=True, wp_local=str(gpo_img2)))
        self.assertEqual((bg_dir / "sddm-login.jpg").read_bytes(), b"GPO-IMG-2")
        self.assertTrue((bg_dir / ".sddm-login-default.jpg").is_file())
        # Revert restores original bytes verbatim
        self.assertTrue(sync_sddm_wallpaper(bg_dir, enabled=False))
        self.assertEqual((bg_dir / "sddm-login.jpg").read_bytes(), b"ORIG-DEFAULT")

        # Case C: legacy tattooed VM (gpo-sddm-* exists without marker/default)
        (bg_dir / ".sddm-login-default.jpg").unlink(missing_ok=True)
        (bg_dir / "sddm-login.jpg").write_bytes(b"LEGACY-GPO")
        (bg_dir / "gpo-sddm-legacy.jpg").write_bytes(b"LEGACY-GPO")
        self.assertTrue(sync_sddm_wallpaper(bg_dir, enabled=False))
        self.assertFalse((bg_dir / "sddm-login.jpg").exists())

    def test_lockscreen_wallpaper_xdg_overlay_and_legacy_cleanup(self) -> None:
        """R-04: Lockscreen wallpaper lives in reversible XDG overlay and cleans up legacy tattoos."""
        uid, gid, user = 20003, 20003, "alopez"
        wp = "/usr/local/share/backgrounds/gpo-lockscreen-abcdef123456.jpg"
        sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user, rules={}, pam_mode=False, lockscreen_wallpaper_path=wp
        )
        lockrc = self.cfg.xdg_base / user / "kscreenlockerrc"
        txt = lockrc.read_text(encoding="utf-8")
        self.assertIn("WallpaperPlugin[$i]=org.kde.image", txt)
        self.assertIn(f"Image[$i]=file://{wp}", txt)

        # Unset -> overlay removed completely
        sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user, rules={}, pam_mode=False, lockscreen_wallpaper_path=""
        )
        self.assertFalse(lockrc.exists())

        # Legacy tattooed user kscreenlockerrc is healed while preserving user [Daemon] settings
        legacy_rc = self.base / "user-kscreenlockerrc"
        legacy_rc.write_text(
            "[Daemon]\nTimeout=5\n\n"
            "[Greeter]\nWallpaperPlugin=org.kde.image\n\n"
            "[Greeter][Wallpaper][org.kde.image][General]\n"
            f"Image=file://{wp}\n",
            encoding="utf-8",
        )
        self.assertTrue(clear_legacy_lockscreen_wallpaper(legacy_rc, uid=uid, gid=gid))
        cleaned = legacy_rc.read_text(encoding="utf-8")
        self.assertIn("Timeout=5", cleaned)
        self.assertNotIn("gpo-lockscreen-", cleaned)
        # Non-GPO user wallpaper is never touched
        user_rc = self.base / "custom-kscreenlockerrc"
        user_rc.write_text(
            "[Greeter]\nWallpaperPlugin=org.kde.image\n\n"
            "[Greeter][Wallpaper][org.kde.image][General]\nImage=file:///home/alopez/Pictures/family.jpg\n",
            encoding="utf-8",
        )
        self.assertFalse(clear_legacy_lockscreen_wallpaper(user_rc, uid=uid, gid=gid))

    def test_desktop_wallpaper_kiosk_apply_and_zero_tattooing_revert(self) -> None:
        """R-16 & R-04: Desktop wallpaper applies under Kiosk via appletsrc + plasmashell restart and reverts cleanly."""
        uid, gid, user = 20004, 20004, "msmith"
        uhome = self.base / "home" / user
        appletsrc = uhome / ".config" / "plasma-org.kde.plasma.desktop-appletsrc"
        appletsrc.parent.mkdir(parents=True, exist_ok=True)
        appletsrc.write_text(
            "[Containments][1]\n"
            "plugin=org.kde.plasma.folder\n"
            "wallpaperplugin=org.kde.image\n"
            "\n"
            "[Containments][1][Wallpaper][org.kde.image][General]\n"
            "Image=file:///usr/share/wallpapers/Next/contents/images/1920x1080.png\n"
            "\n"
            "[Containments][2]\n"
            "plugin=org.kde.panel\n"
            "\n"
            "[Containments][5]\n"
            "plugin=org.kde.desktopcontainment\n"
            "wallpaperplugin=org.kde.image\n",
            encoding="utf-8",
        )
        wp_path = "/usr/local/share/backgrounds/gpo-desktop-deadbeef1234.jpg"

        with mock.patch("agent.system_rules.os.path.exists", return_value=True), \
             mock.patch("agent.system_rules._detect_user_gui_env", return_value={"WAYLAND_DISPLAY": "wayland-0"}), \
             mock.patch("agent.system_rules.subprocess.run") as m_run:
            # Apply with Kiosk active -> bypasses blocked plasma-apply-wallpaperimage, restarts plasmashell
            applied = apply_plasma_wallpaper(
                self.cfg, uid, gid, user, str(uhome), wp_path, "deadbeef1234", kiosk_locked=True
            )
            self.assertTrue(applied)
            cmds = [c.args[0] for c in m_run.call_args_list]
            self.assertTrue(any("stop" in c and "plasma-plasmashell.service" in c for c in cmds))
            self.assertTrue(any("start" in c and "plasma-plasmashell.service" in c for c in cmds))
            self.assertFalse(any("plasma-apply-wallpaperimage" in c for c in cmds))

            updated_txt = appletsrc.read_text(encoding="utf-8")
            self.assertEqual(updated_txt.count(f"Image=file://{wp_path}"), 2)
            self.assertNotIn("[Containments][2][Wallpaper]", updated_txt)

            # Second call is idempotent (no restart)
            m_run.reset_mock()
            self.assertFalse(
                apply_plasma_wallpaper(
                    self.cfg, uid, gid, user, str(uhome), wp_path, "deadbeef1234", kiosk_locked=True
                )
            )
            self.assertEqual(m_run.call_count, 0)

            # Revert -> containment 1 gets original wallpaper back, containment 5 has Image= removed (distro default)
            reverted = revert_plasma_wallpaper(self.cfg, uid, gid, user, str(uhome))
            self.assertTrue(reverted)
            restored_txt = appletsrc.read_text(encoding="utf-8")
            self.assertIn("Image=file:///usr/share/wallpapers/Next/contents/images/1920x1080.png", restored_txt)
            self.assertNotIn("gpo-desktop-", restored_txt)
            self.assertEqual(restored_txt.count("Image="), 1)

        # Subsequent revert call is a no-op
            m_run.reset_mock()
            self.assertFalse(revert_plasma_wallpaper(self.cfg, uid, gid, user, str(uhome)))
            self.assertEqual(m_run.call_count, 0)

    def test_wallpaper_fit_modes_sddm_lockscreen_and_desktop(self) -> None:
        """R-10: Portable fit modes map cleanly to SDDM theme.conf.user, lockscreen FillMode[$i], and desktop FillMode."""
        # 1. SDDM theme.conf.user backgroundFillMode + clean removal on unset
        tdir = self.base / "sddm-fit-theme"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "theme.conf").write_text("[General]\nthemeStyle=dark\n", encoding="utf-8")
        self.assertTrue(apply_sddm_theme_style(tdir, "split", bg_fit="fit"))
        ov = (tdir / "theme.conf.user").read_text(encoding="utf-8")
        self.assertIn("themeStyle=split", ov)
        self.assertIn("backgroundFillMode=fit", ov)
        self.assertFalse(apply_sddm_theme_style(tdir, "split", bg_fit="fit"))  # idempotent
        self.assertTrue(apply_sddm_theme_style(tdir, None, bg_fit="center"))
        ov2 = (tdir / "theme.conf.user").read_text(encoding="utf-8")
        self.assertNotIn("themeStyle=", ov2)
        self.assertIn("backgroundFillMode=center", ov2)
        self.assertTrue(apply_sddm_theme_style(tdir, None, bg_fit=None))
        self.assertFalse((tdir / "theme.conf.user").exists())

        # 2. Lockscreen kscreenlockerrc FillMode[$i] & dark neutral Color[$i]
        uid, gid, user = 20005, 20005, "r10user"
        wp = "/usr/local/share/backgrounds/gpo-lockscreen-r10.jpg"
        sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user, rules={}, pam_mode=False,
            lockscreen_wallpaper_path=wp, lockscreen_wallpaper_fit="center",
        )
        lock_txt = (self.cfg.xdg_base / user / "kscreenlockerrc").read_text(encoding="utf-8")
        self.assertIn("FillMode[$i]=6", lock_txt)
        self.assertIn("Color[$i]=#0f172a", lock_txt)

        # 3. Desktop wallpaper FillMode + Color=#0f172a apply & zero-tattooing revert
        uhome = self.base / "home" / user
        appletsrc = uhome / ".config" / "plasma-org.kde.plasma.desktop-appletsrc"
        appletsrc.parent.mkdir(parents=True, exist_ok=True)
        appletsrc.write_text(
            "[Containments][1]\nplugin=org.kde.plasma.folder\nwallpaperplugin=org.kde.image\n\n"
            "[Containments][1][Wallpaper][org.kde.image][General]\n"
            "Image=file:///usr/share/wallpapers/orig.jpg\nFillMode=1\nColor=#112233\n",
            encoding="utf-8",
        )
        with mock.patch("agent.system_rules.os.path.exists", return_value=True), \
             mock.patch("agent.system_rules._detect_user_gui_env", return_value={"WAYLAND_DISPLAY": "wayland-0"}), \
             mock.patch("agent.system_rules.subprocess.run"):
            self.assertTrue(apply_plasma_wallpaper(
                self.cfg, uid, gid, user, str(uhome), "/usr/local/share/backgrounds/gpo-desktop-r10.jpg", "r10h",
                kiosk_locked=True, fit_mode="center",
            ))
            applied_txt = appletsrc.read_text(encoding="utf-8")
            self.assertIn("FillMode=6", applied_txt)
            self.assertIn("Color=#0f172a", applied_txt)
            # Changing fit mode alone re-applies
            self.assertTrue(apply_plasma_wallpaper(
                self.cfg, uid, gid, user, str(uhome), "/usr/local/share/backgrounds/gpo-desktop-r10.jpg", "r10h",
                kiosk_locked=True, fit_mode="stretch",
            ))
            self.assertIn("FillMode=0", appletsrc.read_text(encoding="utf-8"))
            # Revert restores original FillMode=1 and Color=#112233
            self.assertTrue(revert_plasma_wallpaper(self.cfg, uid, gid, user, str(uhome)))
            restored = appletsrc.read_text(encoding="utf-8")
            self.assertIn("Image=file:///usr/share/wallpapers/orig.jpg", restored)
            self.assertIn("FillMode=1", restored)
            self.assertIn("Color=#112233", restored)

    def test_r11_shares_smb_rw_no_machine_fallback_and_kerberized_nfsv4(self) -> None:
        """R-11: ccache sync, SMB rw never falls back to machine keytab, and NFSv4 mounts with sec=krb5."""
        uid, gid, user = 20011, 20011, "r11user"
        tmp_cc_dir = self.base / "tmp_cc"
        tmp_cc_dir.mkdir()
        src_cc = tmp_cc_dir / f"krb5cc_{uid}_abc123"
        src_cc.write_bytes(b"FAKE-KRB5-TICKET")
        synced = ensure_standard_file_ccache(uid, gid, f"FILE:{src_cc}", tmp_dir=tmp_cc_dir)
        self.assertEqual(synced, f"FILE:{tmp_cc_dir / f'krb5cc_{uid}'}")
        self.assertEqual((tmp_cc_dir / f"krb5cc_{uid}").read_bytes(), b"FAKE-KRB5-TICKET")
        self.assertEqual(ensure_standard_file_ccache(uid, gid, "KCM:", tmp_dir=tmp_cc_dir), "KCM:")

        uhome = self.base / "home" / user
        uhome.mkdir(parents=True)
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            m = mock.MagicMock(stdout="", stderr="")
            if cmd[:3] == ["mount", "-t", "cifs"]:
                # Fail user mount so we verify rw does NOT fall back to kinit -k, while ro DOES
                m.returncode = 1
                m.stderr = "mount error(13): Permission denied"
                return m
            m.returncode = 0
            return m

        with mock.patch("agent.shares.read_proc_mounts", return_value={}), \
             mock.patch("agent.shares.detect_user_krb5_ccache", return_value="KCM:"), \
             mock.patch("agent.shares.subprocess.run", side_effect=fake_run):
            sync_shared_resources(
                self.cfg,
                uid=uid, gid=gid, username=user, uhome=str(uhome),
                shared_list=[
                    {"protocol": "smb", "name": "dept", "source": "//fs01/dept", "mode": "rw"},
                    {"protocol": "nfs", "name": "docs", "source": "fs01:/exports/docs", "mode": "rw", "sec": "krb5i"},
                ],
            )

        # SMB rw failure must NOT invoke machine kinit -k
        self.assertFalse(any(c and c[0] == "kinit" for c in calls))
        # NFSv4 mounts with -t nfs4 and sec=krb5i + creates ~/Shares/docs symlink
        nfs_calls = [c for c in calls if c[:3] == ["mount", "-t", "nfs4"]]
        self.assertEqual(len(nfs_calls), 1)
        self.assertIn("rw,sec=krb5i,soft,timeo=50,retrans=2", nfs_calls[0])
        self.assertTrue((uhome / "Shares" / "docs").is_symlink())
        self.assertFalse((uhome / "Shares" / "dept").exists())

    def test_r15_system_rules_apply_and_revert_live_without_reboot(self) -> None:
        """R-15: disable_tty, disable_sleep, kwin_low_effects, and disable_baloo apply & revert live (no reboot)."""
        etc = self.base / "etc"
        uid, gid, user = 20015, 20015, "r15user"
        uhome = self.base / "home" / user
        uhome.mkdir(parents=True)

        sys_cmds: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            sys_cmds.append(list(cmd))
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        real_exists = os.path.exists
        with mock.patch("agent.system_rules.subprocess.run", side_effect=fake_run), \
             mock.patch(
                 "agent.system_rules.os.path.exists",
                 side_effect=lambda p: True if str(p) == f"/run/user/{uid}/bus" else real_exists(p),
             ), \
             mock.patch("agent.system_rules._detect_user_gui_env", return_value={"WAYLAND_DISPLAY": "wayland-0"}):
            # 1. Enable all four rules -> live mask/reconfigure/try-restart/balooctl6
            res_on = apply_system_rules(
                {"disable_tty": True, "disable_sleep": True, "screen_off_minutes": 10, "kwin_low_effects": True, "disable_baloo": True},
                etc_dir=etc,
            )
            self.assertTrue(res_on["kwin_changed"])
            self.assertIsNotNone(res_on["powerdevil_content"])
            self.assertTrue(any(c[:3] == ["systemctl", "mask", "--now"] and "getty@tty2.service" in c for c in sys_cmds))

            reloaded_on = apply_user_system_rules_live(
                self.cfg, uid=uid, gid=gid, username=user, uhome=str(uhome), sys_result=res_on
            )
            self.assertEqual(reloaded_on, {"powerdevil": True, "baloo": True, "kwin": True})
            self.assertTrue(any("plasma-powerdevil.service" in c for c in sys_cmds))
            self.assertTrue(any("balooctl6" in c and "disable" in c for c in sys_cmds))
            self.assertTrue(any("org.kde.KWin" in c and "reconfigure" in c for c in sys_cmds))

            # 2. Idempotent second pass does not spam live reloads
            sys_cmds.clear()
            res_idem = apply_system_rules(
                {"disable_tty": True, "disable_sleep": True, "screen_off_minutes": 10, "kwin_low_effects": True, "disable_baloo": True},
                etc_dir=etc,
            )
            self.assertFalse(res_idem["kwin_changed"])
            reloaded_idem = apply_user_system_rules_live(
                self.cfg, uid=uid, gid=gid, username=user, uhome=str(uhome), sys_result=res_idem
            )
            self.assertEqual(reloaded_idem, {"powerdevil": False, "baloo": False, "kwin": False})
            self.assertEqual(sys_cmds, [])

            # 3. Revert all four rules -> unmask TTY/sleep, remove managed configs, live reload/re-enable
            res_off = apply_system_rules(
                {"disable_tty": False, "disable_sleep": False, "kwin_low_effects": False, "disable_baloo": False},
                etc_dir=etc,
            )
            self.assertTrue(res_off["kwin_changed"])
            self.assertFalse((etc / "xdg" / "kwinrc").exists())
            self.assertFalse((etc / "xdg" / "baloofilerc").exists())
            self.assertTrue(any(c[:2] == ["systemctl", "unmask"] and "getty@tty2.service" in c for c in sys_cmds))

            reloaded_off = apply_user_system_rules_live(
                self.cfg, uid=uid, gid=gid, username=user, uhome=str(uhome), sys_result=res_off
            )
            self.assertEqual(reloaded_off, {"powerdevil": True, "baloo": True, "kwin": True})
            self.assertFalse((uhome / ".config" / "powerdevilrc").exists())
            self.assertFalse((uhome / ".config" / "baloofilerc").exists())
            self.assertTrue(any("balooctl6" in c and "enable" in c for c in sys_cmds))

    def test_r17_verify_gpo_harness_pass_and_fail(self) -> None:
        """R-17: tools/verify-gpo.py verifies real agent state (PASS) and flags missing state (FAIL)."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("verify_gpo_mod", REPO_ROOT / "tools" / "verify-gpo.py")
        assert spec and spec.loader
        vmod = importlib.util.module_from_spec(spec)
        sys.modules["verify_gpo_mod"] = vmod
        spec.loader.exec_module(vmod)

        etc = self.base / "etc_v17"
        uid, gid, user = 20017, 20017, "v17user"
        uhome = self.base / "home" / user
        uhome.mkdir(parents=True)
        rules = {
            "disable_tty": True,
            "disable_baloo": True,
            "kwin_low_effects": True,
            "block_incognito": True,
            "kiosk_run_command": True,
            "block_terminal_apps": True,
            "block_usb_storage": True,
            "lockscreen_wallpaper": True,
            "lockscreen_wallpaper_path": "lock.jpg",
            "lockscreen_wallpaper_fit": "fit",
        }
        with mock.patch("agent.system_rules.subprocess.run"):
            apply_system_rules(rules, etc_dir=etc)
        apply_browser_policies(self.cfg, rules)
        sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user, rules=rules, pam_mode=False,
            lockscreen_wallpaper_path="/usr/local/share/backgrounds/gpo-lockscreen-1.jpg",
            lockscreen_wallpaper_fit="fit",
        )

        checks = vmod.verify_effective_rules(rules, config=self.cfg, username=user, uid=uid, uhome=str(uhome), etc_dir=etc, mounts={})
        self.assertEqual([c for c in checks if c.status == "FAIL"], [])
        self.assertGreaterEqual(len([c for c in checks if c.status == "PASS"]), 8)
        self.assertTrue(any(c.status == "MANUAL" for c in checks))

        # Remove a guard -> verifier must report FAIL for block_terminal_apps.guard
        (self.cfg.guards_base / user / "konsole.core").unlink()
        checks2 = vmod.verify_effective_rules(rules, config=self.cfg, username=user, uid=uid, uhome=str(uhome), etc_dir=etc, mounts={})
        failed = [c.rule for c in checks2 if c.status == "FAIL"]
        self.assertIn("block_terminal_apps.guard", failed)

    def test_r21_resolve_xdg_layer_dirs_respects_extension_priority(self) -> None:
        """R-21: kbuildsycoca6 XDG dirs respect Contract v1 xdg-layers.d/*.conf extension priority."""
        ldir = self.base / "xdg-layers.d"
        ldir.mkdir()
        (ldir / "20-sample-ext.conf").write_text("/run/sample-ext/xdg/${USER}\n", encoding="utf-8")
        (ldir / "50-core.conf").write_text("/run/linux-ad-gpo/xdg/${USER}\n", encoding="utf-8")

        cfg_dirs, data_dirs = resolve_xdg_layer_dirs("jdoe", Path("/run/linux-ad-gpo/xdg/jdoe"), layers_dir=ldir)
        self.assertTrue(cfg_dirs.startswith("/run/sample-ext/xdg/jdoe:/run/linux-ad-gpo/xdg/jdoe:"))
        self.assertTrue(data_dirs.startswith("/run/sample-ext/xdg/jdoe/share:/run/linux-ad-gpo/xdg/jdoe/share:"))

    def test_gnome_dconf_backend_detect_apply_idempotent_and_revert(self) -> None:
        """GNOME dconf backend skips on KDE-only hosts, applies+locks rules cleanly, and reverts with zero tattooing."""
        dconf_root = self.base / "dconf"
        schemas = self.base / "schemas"
        schemas.mkdir()

        # 1. Pure KDE host (no GNOME schemas) -> automatic no-op
        with mock.patch("agent.gnome_dconf.shutil.which", return_value="/usr/bin/dconf"), \
             mock.patch("agent.gnome_dconf.subprocess.run") as m_run:
            self.assertFalse(is_gnome_present(schemas_dir=schemas))
            res_skip = sync_gnome_dconf({"kiosk_lock_screen": True}, dconf_root=dconf_root, schemas_dir=schemas)
            self.assertEqual(res_skip, {"detected": False, "changed": False, "active": False})
            m_run.assert_not_called()

        # 2. GNOME host detected -> preserves existing distro profile, writes db + locks, runs `dconf update`
        (schemas / "org.gnome.desktop.background.gschema.xml").write_text("<schemalist/>", encoding="utf-8")
        (dconf_root / "profile").mkdir(parents=True)
        (dconf_root / "profile" / "user").write_text("user-db:user\nsystem-db:local\n", encoding="utf-8")

        wp_desktop = self.base / "bg.jpg"
        wp_lock = self.base / "lock.png"
        wp_desktop.write_bytes(b"img")
        wp_lock.write_bytes(b"img2")

        rules = {
            "desktop_wallpaper": True,
            "desktop_wallpaper_path": "bg.jpg",
            "desktop_wallpaper_fit": "center",
            "lockscreen_wallpaper": True,
            "lockscreen_wallpaper_path": "lock.png",
            "lockscreen_wallpaper_fit": "fit",
            "screen_lock_autolock": True,
            "screen_lock_timeout_minutes": 5,
            "kiosk_lock_screen": True,
            "kiosk_user_switching": True,
            "kiosk_unlocked_desktop": True,
            "block_terminal_apps": True,
            "disable_sleep": True,
            "kwin_low_effects": True,
        }
        with mock.patch("agent.gnome_dconf.shutil.which", return_value="/usr/bin/dconf"), \
             mock.patch("agent.gnome_dconf.subprocess.run") as m_run:
            res_apply = sync_gnome_dconf(
                rules,
                desktop_wallpaper_path=str(wp_desktop),
                lockscreen_wallpaper_path=str(wp_lock),
                dconf_root=dconf_root,
                schemas_dir=schemas,
            )
            self.assertEqual(res_apply, {"detected": True, "changed": True, "active": True})
            m_run.assert_called_once()
            self.assertEqual(m_run.call_args[0][0], ["/usr/bin/dconf", "update"])

            profile_txt = (dconf_root / "profile" / "user").read_text(encoding="utf-8")
            self.assertIn("user-db:user", profile_txt)
            self.assertIn("system-db:local", profile_txt)
            self.assertIn("system-db:gpo", profile_txt)

            db_txt = (dconf_root / "db" / "gpo.d" / "00-linux-ad-gpo").read_text(encoding="utf-8")
            locks_txt = (dconf_root / "db" / "gpo.d" / "locks" / "00-linux-ad-gpo").read_text(encoding="utf-8")
            self.assertIn("[org/gnome/desktop/background]", db_txt)
            self.assertIn("picture-options='centered'", db_txt)
            self.assertIn("primary-color='#0f172a'", db_txt)
            self.assertIn("[org/gnome/desktop/screensaver]", db_txt)
            self.assertIn("picture-options='scaled'", db_txt)
            self.assertIn("idle-delay=uint32 300", db_txt)
            self.assertIn("disable-lock-screen=true", db_txt)
            self.assertIn("disable-user-switching=true", db_txt)
            self.assertIn("disable-command-line=true", db_txt)
            self.assertIn("disable-user-extensions=true", db_txt)
            self.assertIn("sleep-inactive-ac-type='nothing'", db_txt)
            self.assertIn("enable-animations=false", db_txt)
            self.assertIn("/org/gnome/desktop/background/picture-uri", locks_txt)
            self.assertIn("/org/gnome/desktop/lockdown/disable-command-line", locks_txt)
            self.assertIn("/org/gnome/shell/disable-user-extensions", locks_txt)

            # 3. Second pass is idempotent -> no redundant `dconf update`
            m_run.reset_mock()
            res_idem = sync_gnome_dconf(
                rules,
                desktop_wallpaper_path=str(wp_desktop),
                lockscreen_wallpaper_path=str(wp_lock),
                dconf_root=dconf_root,
                schemas_dir=schemas,
            )
            self.assertEqual(res_idem, {"detected": True, "changed": False, "active": True})
            m_run.assert_not_called()

            # 4. Revert -> removes managed db + locks and runs `dconf update` once
            res_rev = sync_gnome_dconf({}, dconf_root=dconf_root, schemas_dir=schemas)
            self.assertEqual(res_rev, {"detected": True, "changed": True, "active": False})
            self.assertFalse((dconf_root / "db" / "gpo.d" / "00-linux-ad-gpo").exists())
            self.assertFalse((dconf_root / "db" / "gpo.d" / "locks" / "00-linux-ad-gpo").exists())
            m_run.assert_called_once()

    def test_gnome_dconf_extension_allowlist_dropin(self) -> None:
        """Neutral gnome-extensions.d/*.list unlocks explicit system extensions while blocking user installs."""
        from client.agent.gnome_dconf import read_allowed_gnome_extensions, render_gnome_dconf

        with tempfile.TemporaryDirectory() as td:
            ext_d = Path(td)
            (ext_d / "20-corp.list").write_text("# comment\ncorp-helper@example.internal\ninvalid-no-at\n", encoding="utf-8")
            allowed = read_allowed_gnome_extensions([ext_d])
            self.assertEqual(allowed, ["corp-helper@example.internal"])

            db_txt, locks_txt = render_gnome_dconf(
                {"kiosk_configure_locked": True},
                allowed_extensions=allowed,
            )
            self.assertIn("disable-user-extensions=false", db_txt)
            self.assertIn("enabled-extensions=['corp-helper@example.internal']", db_txt)
            self.assertIn("allow-extension-installation=false", db_txt)
            self.assertIn("/org/gnome/shell/enabled-extensions", locks_txt)
            self.assertIn("/org/gnome/shell/allow-extension-installation", locks_txt)

    def test_r24_hide_unmanaged_epiphany_when_browser_restrictions_active(self) -> None:
        """R-24: hide org.gnome.Epiphany.desktop when managed browser restrictions are active and revert cleanly."""
        uid, gid, user = 20015, 20015, "gnomeuser"
        apps_dir = self.cfg.xdg_base / user / "share" / "applications"

        # Homepage-only policy does NOT hide Epiphany (no security restriction)
        res_hp = sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user,
            rules={"browser_homepage": True, "browser_homepage_url": "https://intranet.example.internal"},
            pam_mode=False,
        )
        self.assertFalse(res_hp["block_unmanaged_browsers"])
        self.assertFalse((apps_dir / "org.gnome.Epiphany.desktop").exists())

        # Any browser restriction hides org.gnome.Epiphany.desktop + epiphany.desktop
        res_on = sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user,
            rules={"browser_url_blocklist": True, "browser_url_blocklist_list": "social.example.com"},
            pam_mode=False,
        )
        self.assertTrue(res_on["block_unmanaged_browsers"])
        ep_file = apps_dir / "org.gnome.Epiphany.desktop"
        self.assertTrue(ep_file.is_file())
        txt = ep_file.read_text(encoding="utf-8")
        self.assertIn("Hidden=true", txt)
        self.assertIn("NoDisplay=true", txt)
        self.assertTrue((apps_dir / "epiphany.desktop").is_file())

        # Disabling browser restrictions removes the hidden overlays cleanly
        res_off = sync_kde_kiosk_and_guards(
            self.cfg, uid=uid, gid=gid, username=user,
            rules={"browser_url_blocklist": False},
            pam_mode=False,
        )
        self.assertFalse(res_off["block_unmanaged_browsers"])
        self.assertFalse(ep_file.exists())
        self.assertFalse((apps_dir / "epiphany.desktop").exists())

    def test_sudo_groups_visudo_validation_idempotency_and_revert(self) -> None:
        """Declarative sudo_groups writes 0440 drop-in only if visudo -cf passes and reverts cleanly."""
        etc = self.base / "etc"
        sudo_file = etc / "sudoers.d" / "50-linux-ad-gpo"
        rules_on = {
            "sudo_groups_enabled": True,
            "sudo_groups": [
                {"group": "Domain Admins", "nopasswd": False},
                {"group": "Linux-Ops", "nopasswd": True},
                {"group": "bad;injection", "nopasswd": True},
            ],
        }

        # 1. Failed visudo -cf refuses to create target and cleans up temp file
        fail_proc = mock.MagicMock(returncode=1, stdout="", stderr="syntax error")
        with mock.patch("agent.system_rules.subprocess.run", return_value=fail_proc) as m_run:
            res_fail = sync_sudo_groups(rules_on, etc_dir=etc, visudo_bin="/usr/sbin/visudo")
            self.assertFalse(res_fail["validated"])
            self.assertFalse(res_fail["active"])
            self.assertFalse(sudo_file.exists())
            self.assertEqual(list((etc / "sudoers.d").glob("*.tmp")), [])
            self.assertEqual(m_run.call_args[0][0][:2], ["/usr/sbin/visudo", "-cf"])

        # 2. Passing visudo -cf writes 0440 file with SSSD lowercase + escaped spaces
        ok_proc = mock.MagicMock(returncode=0, stdout="parsed OK", stderr="")
        with mock.patch("agent.system_rules.subprocess.run", return_value=ok_proc) as m_run:
            res_ok = sync_sudo_groups(rules_on, etc_dir=etc, visudo_bin="/usr/sbin/visudo")
            self.assertTrue(res_ok["validated"])
            self.assertTrue(res_ok["active"])
            self.assertTrue(res_ok["changed"])
            self.assertTrue(sudo_file.is_file())
            self.assertEqual(oct(sudo_file.stat().st_mode & 0o777), "0o440")
            txt = sudo_file.read_text(encoding="utf-8")
            self.assertIn(r"%domain\ admins ALL=(ALL:ALL) ALL", txt)
            self.assertIn("%linux-ops ALL=(ALL:ALL) NOPASSWD: ALL", txt)
            self.assertNotIn("bad;injection", txt)
            m_run.assert_called_once()

            # 3. Second call is idempotent -> skips visudo
            m_run.reset_mock()
            res_idem = sync_sudo_groups(rules_on, etc_dir=etc, visudo_bin="/usr/sbin/visudo")
            self.assertTrue(res_idem["active"])
            self.assertFalse(res_idem["changed"])
            m_run.assert_not_called()

        # 4. Disable/unset removes 50-linux-ad-gpo cleanly (zero tattooing)
        res_off = sync_sudo_groups({"sudo_groups_enabled": False}, etc_dir=etc, visudo_bin="/usr/sbin/visudo")
        self.assertFalse(res_off["active"])
        self.assertTrue(res_off["changed"])
        self.assertFalse(sudo_file.exists())

    def test_cups_printers_apply_idempotent_and_zero_tattooing_revert(self) -> None:
        """CUPS printers GPO installs IPP Everywhere queues, sets default, stays idempotent, and removes only managed queues."""
        from agent.printers import sync_printers

        cmds: list[list[str]] = []

        def fake_run(cmd, **_kwargs):
            cmds.append(list(cmd))
            if cmd[0].endswith("lpstat"):
                return mock.MagicMock(returncode=0, stdout="printer Lab1_HP is idle.\nprinter Local_USB is idle.\n")
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        rules_on = {
            "printers_enabled": True,
            "printers": [
                {"name": "Lab1_HP", "uri": "ipp://10.10.0.50/ipp/print", "location": "Lab 1", "default": True, "state": "present"},
            ],
        }
        with mock.patch("agent.printers.subprocess.run", side_effect=fake_run):
            r1 = sync_printers(self.cfg, rules_on, lpadmin_bin="/usr/sbin/lpadmin", lpstat_bin="/usr/bin/lpstat")
            self.assertEqual(r1["added"], ["Lab1_HP"])
            self.assertEqual(r1["default"], "Lab1_HP")
            self.assertTrue(any("-m" in c and "everywhere" in c and "Lab1_HP" in c for c in cmds))
            self.assertTrue(any("-d" in c and "Lab1_HP" in c for c in cmds))

            # Second pass is idempotent -> no lpadmin -p or -d calls
            cmds.clear()
            r2 = sync_printers(self.cfg, rules_on, lpadmin_bin="/usr/sbin/lpadmin", lpstat_bin="/usr/bin/lpstat")
            self.assertEqual(r2["added"], [])
            self.assertFalse(any(c[0].endswith("lpadmin") for c in cmds))

            # Disable/unlink removes ONLY managed Lab1_HP (never touches unmanaged Local_USB)
            cmds.clear()
            r3 = sync_printers(self.cfg, {"printers_enabled": False}, lpadmin_bin="/usr/sbin/lpadmin", lpstat_bin="/usr/bin/lpstat")
            self.assertEqual(r3["removed"], ["Lab1_HP"])
            self.assertTrue(any(c == ["/usr/sbin/lpadmin", "-x", "Lab1_HP"] for c in cmds))
            self.assertFalse(any("Local_USB" in c for c in cmds))
            self.assertFalse((Path(self.cfg.cache_dir) / "managed-printers.json").exists())

    def test_xdg_folder_redirection_online_offline_fallback_and_revert(self) -> None:
        """Bind-mount Folder Redirection mounts selected folders onto localized XDG dirs and cleanly unmounts offline/on disable."""
        from agent.folder_redirection import sync_folder_redirection

        uid, gid, user = 20020, 20020, "alice"
        uhome = self.base / "home" / user
        (uhome / ".config").mkdir(parents=True)
        udirs = uhome / ".config" / "user-dirs.dirs"
        # Spanish locale XDG paths — bind-mount must target ~/Documentos and ~/Escritorio!
        orig_content = 'XDG_DESKTOP_DIR="$HOME/Escritorio"\nXDG_DOCUMENTS_DIR="$HOME/Documentos"\n'
        udirs.write_text(orig_content, encoding="utf-8")

        share_root = uhome / "Shares" / "Homes"
        share_root.mkdir(parents=True)
        rules_on = {
            "folder_redirection_enabled": True,
            "folder_redirection_share": "homes",  # lowercase tests case-insensitive match against ~/Shares/Homes
            "folder_redirection_per_user_subdir": True,
            "folder_redirection_folders": ["DOCUMENTS", "DESKTOP"],
        }

        mounted_binds: dict[str, str] = {}
        mount_calls: list[tuple[str, str]] = []
        umount_calls: list[str] = []

        def fake_mount(src: str, dst: str) -> tuple[bool, str]:
            mount_calls.append((src, dst))
            mounted_binds[dst] = src
            return True, ""

        def fake_umount(dst: str) -> tuple[bool, str]:
            umount_calls.append(dst)
            mounted_binds.pop(dst, None)
            return True, ""

        def build_mounts(share_online: bool) -> dict[str, dict[str, object]]:
            m: dict[str, dict[str, object]] = {}
            if share_online:
                m[str(share_root.resolve())] = {"fstype": "cifs", "source": "//fs01/Homes", "opts": {"rw"}}
            for dst, src in mounted_binds.items():
                m[dst] = {"fstype": "cifs", "source": src, "opts": {"rw"}}
            return m

        # 1. Offline (share not in /proc/mounts) -> does NOT bind-mount or alter user-dirs.dirs
        r_off = sync_folder_redirection(
            self.cfg, uid=uid, gid=gid, username=user, uhome=uhome, rules=rules_on,
            mounts=build_mounts(False), mount_fn=fake_mount, umount_fn=fake_umount,
        )
        self.assertFalse(r_off["active"])
        self.assertTrue(r_off["offline_fallback"])
        self.assertEqual(mount_calls, [])
        self.assertEqual(udirs.read_text(encoding="utf-8"), orig_content)

        # 2. Online (share mounted) -> bind-mounts onto localized ~/Documentos and ~/Escritorio
        r_on = sync_folder_redirection(
            self.cfg, uid=uid, gid=gid, username=user, uhome=uhome, rules=rules_on,
            mounts=build_mounts(True), mount_fn=fake_mount, umount_fn=fake_umount,
        )
        self.assertTrue(r_on["active"])
        self.assertTrue(r_on["changed"])
        self.assertEqual(str(uhome / "Documentos") in mounted_binds, True)
        self.assertEqual(str(uhome / "Escritorio") in mounted_binds, True)
        self.assertEqual(mounted_binds[str(uhome / "Documentos")], str(share_root.resolve() / "alice" / "Documents"))
        self.assertEqual(mounted_binds[str(uhome / "Escritorio")], str(share_root.resolve() / "alice" / "Desktop"))
        self.assertTrue((share_root / "alice" / "Documents").is_dir())
        self.assertEqual(udirs.read_text(encoding="utf-8"), orig_content)

        # 2b. Idempotent re-sync -> zero extra mount calls
        prev_n = len(mount_calls)
        r_idem = sync_folder_redirection(
            self.cfg, uid=uid, gid=gid, username=user, uhome=uhome, rules=rules_on,
            mounts=build_mounts(True), mount_fn=fake_mount, umount_fn=fake_umount,
        )
        self.assertTrue(r_idem["active"])
        self.assertFalse(r_idem["changed"])
        self.assertEqual(len(mount_calls), prev_n)

        # 3. Network drops (backing share unmounted) -> automatically unmounts both bind-mounts!
        r_drop = sync_folder_redirection(
            self.cfg, uid=uid, gid=gid, username=user, uhome=uhome, rules=rules_on,
            mounts=build_mounts(False), mount_fn=fake_mount, umount_fn=fake_umount,
        )
        self.assertFalse(r_drop["active"])
        self.assertTrue(r_drop["offline_fallback"])
        self.assertTrue(r_drop["changed"])
        self.assertEqual(mounted_binds, {})
        self.assertIn(str(uhome / "Documentos"), umount_calls)
        self.assertIn(str(uhome / "Escritorio"), umount_calls)

    def test_user_avatar_sync_accountsservice_and_zero_tattooing(self) -> None:
        import hashlib

        uhome = self.base / "home" / "alice"
        uhome.mkdir(parents=True)
        acct_dir = self.base / "AccountsService"
        (acct_dir / "users").mkdir(parents=True)
        user_cfg = acct_dir / "users" / "alice"
        user_cfg.write_text("[User]\nSession=plasma\nSystemAccount=false\n", encoding="utf-8")

        jpeg_blob = b"\xff\xd8\xff\xe0MOCKJPEGAVATAR" * 8
        sha = hashlib.sha256(jpeg_blob).hexdigest()
        downloads: list[str] = []

        class FakeClient:
            def download_user_photo(self, username: str) -> bytes | None:
                downloads.append(username)
                return jpeg_blob

        client = FakeClient()

        # 0. Unmanaged manual ~/.face.icon is untouched when AD has no photo
        manual_face = uhome / ".face.icon"
        manual_face.write_bytes(b"manual-avatar")
        r0 = sync_user_avatar(
            self.cfg, client, uid=10042, gid=10000, username="alice",
            uhome=str(uhome), photo_sha="", accounts_dir=acct_dir,
        )
        self.assertEqual(r0["action"], "noop")
        self.assertEqual(manual_face.read_bytes(), b"manual-avatar")
        self.assertEqual(downloads, [])

        # 1. Sync AD photo -> writes AccountsService icon + preserves Session=plasma + writes ~/.face.icon
        r1 = sync_user_avatar(
            self.cfg, client, uid=10042, gid=10000, username="alice",
            uhome=str(uhome), photo_sha=sha, accounts_dir=acct_dir,
        )
        self.assertEqual(r1["action"], "updated")
        self.assertEqual(downloads, ["alice"])
        icon_file = acct_dir / "icons" / "alice"
        self.assertEqual(icon_file.read_bytes(), jpeg_blob)
        self.assertEqual(manual_face.read_bytes(), jpeg_blob)
        cfg_txt = user_cfg.read_text(encoding="utf-8")
        self.assertIn("Session=plasma", cfg_txt)
        self.assertIn(f"Icon={icon_file}", cfg_txt)

        # 2. Idempotent re-sync with same SHA -> zero extra downloads
        r2 = sync_user_avatar(
            self.cfg, client, uid=10042, gid=10000, username="alice",
            uhome=str(uhome), photo_sha=sha, accounts_dir=acct_dir,
        )
        self.assertEqual(r2["action"], "unchanged")
        self.assertEqual(len(downloads), 1)

        # 3. Offline cache with empty photo_sha preserves synced avatar
        r3 = sync_user_avatar(
            self.cfg, client, uid=10042, gid=10000, username="alice",
            uhome=str(uhome), photo_sha="", from_cache=True, accounts_dir=acct_dir,
        )
        self.assertEqual(r3["action"], "offline_preserved")
        self.assertTrue(icon_file.is_file())
        self.assertTrue(manual_face.is_file())

        # 4. Photo removed in AD (online) -> cleans up managed files while preserving Session=plasma
        r4 = sync_user_avatar(
            self.cfg, client, uid=10042, gid=10000, username="alice",
            uhome=str(uhome), photo_sha="", from_cache=False, accounts_dir=acct_dir,
        )
        self.assertEqual(r4["action"], "reverted")
        self.assertFalse(icon_file.exists())
        self.assertFalse(manual_face.exists())
        cfg_after = user_cfg.read_text(encoding="utf-8")
        self.assertIn("Session=plasma", cfg_after)
        self.assertNotIn("Icon=", cfg_after)

    def test_selinux_mount_command_and_kcm_ccache(self) -> None:
        from agent.shares import build_mount_command, ensure_standard_file_ccache, is_selinux_enforcing

        # 1. is_selinux_enforcing reads /sys/fs/selinux/enforce cleanly
        enf = self.base / "enforce"
        self.assertFalse(is_selinux_enforcing(enf))
        enf.write_text("0\n", encoding="utf-8")
        self.assertFalse(is_selinux_enforcing(enf))
        enf.write_text("1\n", encoding="utf-8")
        self.assertTrue(is_selinux_enforcing(enf))

        # 2. build_mount_command wraps with transient systemd-run ONLY when SELinux is enforcing
        self.assertEqual(
            build_mount_command(
                "-t", "cifs", "//dc/Users", "/mnt",
                selinux_enforcing=True, systemd_run_path="/usr/bin/systemd-run",
                mount_path="/usr/bin/mount", krb5_ccname="KCM:",
            ),
            [
                "/usr/bin/systemd-run", "--wait", "--collect", "--quiet",
                "-E", "KRB5CCNAME=KCM:", "--", "/usr/bin/mount",
                "-t", "cifs", "//dc/Users", "/mnt",
            ],
        )
        self.assertEqual(
            build_mount_command(
                "-t", "cifs", "//dc/Users", "/mnt",
                selinux_enforcing=False, systemd_run_path="/usr/bin/systemd-run",
            ),
            ["mount", "-t", "cifs", "//dc/Users", "/mnt"],
        )
        self.assertEqual(
            build_mount_command(
                "-t", "cifs", "//dc/Users", "/mnt",
                selinux_enforcing=True, systemd_run_path="",
            ),
            ["mount", "-t", "cifs", "//dc/Users", "/mnt"],
        )

        # 3. KCM: ccache (Fedora sssd-kcm) passes through ensure_standard_file_ccache untouched
        self.assertEqual(
            ensure_standard_file_ccache(10042, 10000, "KCM:", tmp_dir=self.base),
            "KCM:",
        )
        self.assertEqual(
            ensure_standard_file_ccache(10042, 10000, "KCM:10042", tmp_dir=self.base),
            "KCM:10042",
        )

    def test_browser_kerberos_sso_spnego_policies(self) -> None:
        from agent.browsers import build_browser_policies

        # 1. Disabled -> no SPNEGO / AuthServerAllowlist keys emitted
        c0, f0 = build_browser_policies({"browser_kerberos_sso": False, "browser_kerberos_sso_domains": "corp.local"}, domain="ad.example.org")
        self.assertNotIn("AuthServerAllowlist", c0)
        self.assertNotIn("Authentication", f0)

        # 2. Enabled with blank domains -> uses joined AD domain automatically
        c1, f1 = build_browser_policies({"browser_kerberos_sso": True}, domain="ad.qlman.internal")
        self.assertEqual(c1["AuthServerAllowlist"], "*.ad.qlman.internal")
        self.assertEqual(f1["Authentication"], {"SPNEGO": ["ad.qlman.internal"], "AllowNonFQDN": {"SPNEGO": True}, "Locked": True})

        # 3. Enabled with explicit custom domain list
        c2, f2 = build_browser_policies(
            {"browser_kerberos_sso": True, "browser_kerberos_sso_domains": "apps.school.edu, https://sso.example.org/login"},
            domain="ad.qlman.internal",
        )
        self.assertEqual(c2["AuthServerAllowlist"], "*.apps.school.edu,*.sso.example.org")
        self.assertEqual(f2["Authentication"]["SPNEGO"], ["apps.school.edu", "sso.example.org"])

    def test_block_add_person_blocks_firefox_profiles_and_chrome_guest(self) -> None:
        from agent.browsers import build_browser_policies

        c_off, f_off = build_browser_policies({"block_add_person": False})
        self.assertNotIn("BrowserAddPersonEnabled", c_off)
        self.assertNotIn("BrowserGuestModeEnabled", c_off)
        self.assertNotIn("BlockAboutProfiles", f_off)
        self.assertNotIn("DisableProfileRefresh", f_off)
        self.assertNotIn("DisableProfileImport", f_off)

        c_on, f_on = build_browser_policies({"block_add_person": True})
        self.assertIs(c_on["BrowserAddPersonEnabled"], False)
        self.assertIs(c_on["BrowserGuestModeEnabled"], False)
        self.assertIs(f_on["BlockAboutProfiles"], True)
        self.assertIs(f_on["DisableProfileRefresh"], True)
        self.assertIs(f_on["DisableProfileImport"], True)

    def test_firefox_certificates_import_enterprise_roots(self) -> None:
        from agent.browsers import build_browser_policies

        _, f_none = build_browser_policies({})
        self.assertNotIn("Certificates", f_none)

        _, f_ca = build_browser_policies({}, ca_cert="/etc/linux-ad-gpo/ca.pem")
        self.assertEqual(
            f_ca["Certificates"],
            {"ImportEnterpriseRoots": True, "Install": ["/etc/linux-ad-gpo/ca.pem"]},
        )

    def test_render_sudoers_dropin_disables_targetpw(self) -> None:
        from agent.system_rules import render_sudoers_dropin

        out = render_sudoers_dropin([{"group": "Domain Admins", "nopasswd": False}])
        self.assertIn(r"Defaults:%domain\ admins !targetpw", out)
        self.assertIn(r"%domain\ admins ALL=(ALL:ALL) ALL", out)

    def test_screen_lock_timeout_zero_disables_autolock(self) -> None:
        from agent import kiosk

        kiosk.sync_kde_kiosk_and_guards(
            self.cfg,
            uid=1001,
            gid=os.getgid(),
            username="alice_lock0",
            rules={"screen_lock_autolock": True, "screen_lock_timeout_minutes": 0},
        )
        rc_zero = (self.cfg.xdg_base / "alice_lock0" / "kscreenlockerrc").read_text(encoding="utf-8")
        self.assertIn("Autolock[$i]=false", rc_zero)
        self.assertIn("LockOnResume[$i]=false", rc_zero)
        self.assertNotIn("Timeout[$i]=10", rc_zero)

        kiosk.sync_kde_kiosk_and_guards(
            self.cfg,
            uid=1001,
            gid=os.getgid(),
            username="alice_lock0",
            rules={"screen_lock_autolock": True},
        )
        rc_def = (self.cfg.xdg_base / "alice_lock0" / "kscreenlockerrc").read_text(encoding="utf-8")
        self.assertIn("Autolock[$i]=true", rc_def)
        self.assertIn("Timeout[$i]=10", rc_def)


if __name__ == "__main__":
    unittest.main()
