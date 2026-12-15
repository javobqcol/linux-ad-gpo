# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the AD-neutral GPO precedence engine."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from server.api.ad_directory import ADPrincipal
from server.api.gpo_engine import evaluate_from_sysvol, evaluate_gpo


class TestGpoEngine(unittest.TestCase):
    def test_nested_ou_and_machine_to_user_precedence(self) -> None:
        policies = {
            "m-root-ou": {
                "name": "Machine Root OU",
                "scope": "machine",
                "rules": {
                    "disable_sleep": True,
                    "screen_off_minutes": 15,
                    "kwin_low_effects": True,
                    "shared_flag": "m-root",
                },
            },
            "m-child-ou": {
                "name": "Machine Child OU",
                "scope": "machine",
                "rules": {
                    "screen_off_minutes": 30,
                    "shared_flag": "m-child",
                },
            },
            "m-group": {
                "name": "Machine Group",
                "scope": "machine",
                "rules": {"shared_flag": "m-group"},
            },
            "m-host": {
                "name": "Machine Direct",
                "scope": "machine",
                "rules": {"shared_flag": "m-host"},
            },
            "u-root-ou": {
                "name": "User Root OU",
                "scope": "user",
                "rules": {
                    "block_incognito": True,
                    "kiosk_menuedit": True,
                    "shared_flag": "u-root",
                },
            },
            "u-leaf-ou": {
                "name": "User Leaf OU",
                "scope": "user",
                "rules": {
                    "kiosk_menuedit": False,
                    "shared_flag": "u-leaf",
                },
            },
            "u-group": {
                "name": "User Group",
                "scope": "user",
                "rules": {
                    "block_incognito": False,
                    "shared_flag": "u-group",
                },
            },
            "u-direct": {
                "name": "User Direct",
                "scope": "user",
                "rules": {"shared_flag": "u-direct"},
            },
        }

        # Intentionally scrambled link order to verify deterministic sorting
        links = [
            {"gpo_id": "u-direct", "target_type": "user", "target_id": "alice", "enabled": True},
            {"gpo_id": "u-leaf-ou", "target_type": "ou", "target_id": "ou=dev,ou=engineering", "enabled": True},
            {"gpo_id": "m-host", "target_type": "computer", "target_id": "wkst-01", "enabled": True},
            {"gpo_id": "u-root-ou", "target_type": "ou", "target_id": "ou=engineering", "enabled": True},
            {"gpo_id": "m-child-ou", "target_type": "ou", "target_id": "ou=floor2,ou=workstations", "enabled": True},
            {"gpo_id": "m-group", "target_type": "group", "target_id": "gpu-hosts", "enabled": True},
            {"gpo_id": "m-root-ou", "target_type": "ou", "target_id": "ou=workstations", "enabled": True},
            {"gpo_id": "u-group", "target_type": "group", "target_id": "admins", "enabled": True},
        ]

        comp = ADPrincipal(
            name="wkst-01",
            dn="CN=WKST-01,OU=Floor2,OU=Workstations,DC=ad,DC=example,DC=internal",
            ancestor_ous=["ou=workstations", "ou=floor2,ou=workstations"],
            groups={"gpu-hosts"},
        )
        user = ADPrincipal(
            name="alice",
            dn="CN=Alice,OU=Dev,OU=Engineering,DC=ad,DC=example,DC=internal",
            ancestor_ous=["ou=engineering", "ou=dev,ou=engineering"],
            groups={"admins"},
        )

        res = evaluate_gpo(
            host="WKST-01",
            user="alice",
            computer=comp,
            user_principal=user,
            policies=policies,
            links=links,
        )

        self.assertTrue(res["ok"])
        self.assertEqual(
            res["policy_ids"],
            ["m-root-ou", "m-child-ou", "m-group", "m-host", "u-root-ou", "u-leaf-ou", "u-group", "u-direct"],
        )
        self.assertEqual(res["rules"]["screen_off_minutes"], 30)
        self.assertFalse(res["rules"]["kiosk_menuedit"])
        self.assertFalse(res["rules"]["block_incognito"])
        self.assertEqual(res["rules"]["shared_flag"], "u-direct")
        self.assertTrue(res["rules_hash"].startswith("sha256:"))

    def test_disabled_links_and_short_ou_name_matching(self) -> None:
        policies = {
            "p1": {"name": "Base", "scope": "machine", "rules": {"disable_baloo": True}},
            "p2": {"name": "Disabled", "scope": "machine", "rules": {"disable_baloo": False}},
        }
        links = [
            {"gpo_id": "p1", "target_type": "ou", "target_id": "workstations", "enabled": True},
            {"gpo_id": "p2", "target_type": "ou", "target_id": "ou=workstations", "enabled": False},
        ]
        comp = ADPrincipal(name="pc-01", ancestor_ous=["ou=workstations"])
        res = evaluate_gpo(
            host="PC-01",
            user="",
            computer=comp,
            user_principal=ADPrincipal(name=""),
            policies=policies,
            links=links,
        )
        self.assertEqual(res["policy_ids"], ["p1"])
        self.assertTrue(res["rules"]["disable_baloo"])

    def test_dependent_guards_ignore_uncontrolled_fields(self) -> None:
        policies = {
            "p1": {
                "name": "Guarded",
                "scope": "user",
                "rules": {
                    "desktop_wallpaper": False,
                    "desktop_wallpaper_path": "should-not-apply.jpg",
                    "screen_lock_autolock": False,
                    "screen_lock_timeout_minutes": 99,
                    "flatpak_enabled": False,
                    "flatpak_remote_url": "https://ignored.example/repo",
                },
            }
        }
        links = [{"gpo_id": "p1", "target_type": "user", "target_id": "bob", "enabled": True}]
        res = evaluate_gpo(
            host="PC-01",
            user="bob",
            computer=ADPrincipal(name="pc-01"),
            user_principal=ADPrincipal(name="bob"),
            policies=policies,
            links=links,
        )
        self.assertNotIn("desktop_wallpaper_path", res["rules"])
        self.assertNotIn("screen_lock_timeout_minutes", res["rules"])
        self.assertNotIn("flatpak_remote_url", res["rules"])

    def test_sddm_theme_style_validation_and_machine_only(self) -> None:
        policies = {
            "m-ou": {"name": "OU Light", "scope": "machine", "rules": {"sddm_theme_style": " LIGHT "}},
            "m-host-bad": {"name": "Host Bad", "scope": "machine", "rules": {"sddm_theme_style": "neon"}},
            "m-host-empty": {"name": "Host Empty", "scope": "machine", "rules": {"sddm_theme_style": ""}},
            "u-user": {"name": "User Split", "scope": "user", "rules": {"sddm_theme_style": "split"}},
        }
        links = [
            {"gpo_id": "m-ou", "target_type": "ou", "target_id": "workstations", "enabled": True},
            {"gpo_id": "m-host-bad", "target_type": "computer", "target_id": "pc-01", "enabled": True},
            {"gpo_id": "m-host-empty", "target_type": "computer", "target_id": "pc-01", "enabled": True},
            {"gpo_id": "u-user", "target_type": "user", "target_id": "bob", "enabled": True},
        ]
        res = evaluate_gpo(
            host="PC-01",
            user="bob",
            computer=ADPrincipal(name="pc-01", ancestor_ous=["ou=workstations"]),
            user_principal=ADPrincipal(name="bob"),
            policies=policies,
            links=links,
        )
        # Normalized; invalid/empty host values inherit the OU value; user scope is ignored.
        self.assertEqual(res["rules"]["sddm_theme_style"], "light")

        res_none = evaluate_gpo(
            host="PC-01",
            user="bob",
            computer=ADPrincipal(name="pc-01"),
            user_principal=ADPrincipal(name="bob"),
            policies={"u-user": policies["u-user"]},
            links=[links[3]],
        )
        self.assertNotIn("sddm_theme_style", res_none["rules"])

    def test_wallpaper_fit_modes_validation_guards_and_machine_only(self) -> None:
        policies = {
            "m-ou": {
                "name": "Machine WP Fit",
                "scope": "machine",
                "rules": {
                    "sddm_login_wallpaper": True,
                    "sddm_login_wallpaper_path": "corp.jpg",
                    "sddm_login_wallpaper_fit": "FIT",
                },
            },
            "m-host-off": {
                "name": "Machine WP Off",
                "scope": "machine",
                "rules": {
                    "sddm_login_wallpaper": False,
                    "sddm_login_wallpaper_fit": "stretch",
                },
            },
            "u-ou": {
                "name": "User WP Fit",
                "scope": "user",
                "rules": {
                    "desktop_wallpaper": True,
                    "desktop_wallpaper_path": "desk.jpg",
                    "desktop_wallpaper_fit": "center",
                    "lockscreen_wallpaper": True,
                    "lockscreen_wallpaper_path": "lock.jpg",
                    "lockscreen_wallpaper_fit": "stretch",
                    "sddm_login_wallpaper": True,
                    "sddm_login_wallpaper_fit": "stretch",
                },
            },
            "u-invalid": {
                "name": "User Invalid Fit",
                "scope": "user",
                "rules": {
                    "desktop_wallpaper": True,
                    "desktop_wallpaper_fit": "bogus",
                },
            },
        }
        links = [
            {"gpo_id": "m-ou", "target_type": "ou", "target_id": "workstations", "enabled": True},
            {"gpo_id": "u-ou", "target_type": "ou", "target_id": "users", "enabled": True},
            {"gpo_id": "u-invalid", "target_type": "user", "target_id": "alice", "enabled": True},
        ]
        res = evaluate_gpo(
            host="PC-01",
            user="alice",
            computer=ADPrincipal(name="pc-01", ancestor_ous=["ou=workstations"]),
            user_principal=ADPrincipal(name="alice", ancestor_ous=["ou=users"]),
            policies=policies,
            links=links,
        )
        self.assertEqual(res["rules"]["sddm_login_wallpaper_fit"], "fit")
        self.assertEqual(res["rules"]["desktop_wallpaper_fit"], "center")
        self.assertEqual(res["rules"]["lockscreen_wallpaper_fit"], "stretch")

        # Dependent guard ignores fit when wallpaper toggle is False
        res_off = evaluate_gpo(
            host="PC-01",
            user="alice",
            computer=ADPrincipal(name="pc-01"),
            user_principal=ADPrincipal(name="alice"),
            policies={"m-host-off": policies["m-host-off"]},
            links=[{"gpo_id": "m-host-off", "target_type": "computer", "target_id": "pc-01", "enabled": True}],
        )
        self.assertNotIn("sddm_login_wallpaper_fit", res_off["rules"])

    def test_shared_resources_and_logon_scripts_merge_and_override(self) -> None:
        policies = {
            "parent": {
                "name": "Parent",
                "scope": "user",
                "rules": {
                    "shared_resources": [
                        {"protocol": "smb", "name": "Public", "source": "//dc01/public", "mode": "ro"},
                        {"protocol": "nfs", "name": "Datasets", "source": "dc01:/srv/datasets", "mode": "ro"},
                    ],
                    "logon_scripts_enabled": True,
                    "logon_scripts": [
                        {"name": "mount-extra", "code": "echo hi", "state": "enabled"},
                        {"name": "cleanup", "code": "echo clean", "state": "enabled"},
                    ],
                },
            },
            "child": {
                "name": "Child",
                "scope": "user",
                "rules": {
                    "shared_resources": [
                        {"protocol": "smb", "name": "Public", "source": "//dc01/public", "mode": "rw"},
                        {"protocol": "nfs", "name": "Datasets", "source": "dc01:/srv/datasets", "enabled": False},
                        {"protocol": "nfs", "name": "HomeData", "source": "fs01:/exports/home", "mode": "rw", "sec": "krb5p"},
                    ],
                    "logon_scripts": [
                        {"name": "mount-extra", "code": "", "state": "unset"},
                        {"name": "cleanup", "code": "", "state": "disabled"},
                    ],
                },
            },
        }
        links = [
            {"gpo_id": "parent", "target_type": "ou", "target_id": "ou=staff", "enabled": True},
            {"gpo_id": "child", "target_type": "group", "target_id": "leads", "enabled": True},
        ]
        user = ADPrincipal(name="sara", ancestor_ous=["ou=staff"], groups={"leads"})
        res = evaluate_gpo(
            host="PC-01",
            user="sara",
            computer=ADPrincipal(name="pc-01"),
            user_principal=user,
            policies=policies,
            links=links,
        )
        shares = res["rules"]["shared_resources"]
        self.assertEqual(len(shares), 2)
        self.assertEqual(shares[0]["source"], "//dc01/public")
        self.assertEqual(shares[0]["mode"], "rw")
        self.assertNotIn("sec", shares[0])
        self.assertEqual(shares[1]["protocol"], "nfs")
        self.assertEqual(shares[1]["sec"], "krb5p")

        scripts = res["rules"]["logon_scripts"]
        self.assertEqual(len(scripts), 1)
        self.assertEqual(scripts[0]["name"], "mount-extra")

        # Now verify master switch clears inherited scripts
        policies["override"] = {
            "name": "NoScripts",
            "scope": "user",
            "rules": {"logon_scripts_enabled": False},
        }
        links.append({"gpo_id": "override", "target_type": "user", "target_id": "sara", "enabled": True})
        res2 = evaluate_gpo(
            host="PC-01",
            user="sara",
            computer=ADPrincipal(name="pc-01"),
            user_principal=user,
            policies=policies,
            links=links,
        )
        self.assertNotIn("logon_scripts", res2["rules"])
        self.assertFalse(res2["rules"]["logon_scripts_enabled"])

    def test_flatpak_apps_merge_states_and_validation(self) -> None:
        policies = {
            "base": {
                "name": "Base Software",
                "scope": "machine",
                "rules": {
                    "flatpak_enabled": True,
                    "flatpak_remote_name": "flathub",
                    "flatpak_apps": [
                        "org.libreoffice.LibreOffice",
                        {"id": "org.gimp.GIMP", "state": "install"},
                        {"id": "bad id; rm -rf /", "state": "install"},
                    ],
                },
            },
            "floor2": {
                "name": "Floor 2 Override",
                "scope": "machine",
                "rules": {
                    "flatpak_apps": [
                        {"id": "org.gimp.GIMP", "state": "absent"},
                        {"id": "org.libreoffice.LibreOffice", "state": "unset"},
                        {"id": "org.inkscape.Inkscape", "state": "install"},
                    ],
                },
            },
        }
        links = [
            {"gpo_id": "base", "target_type": "ou", "target_id": "ou=workstations", "enabled": True},
            {"gpo_id": "floor2", "target_type": "ou", "target_id": "ou=floor2,ou=workstations", "enabled": True},
        ]
        comp = ADPrincipal(name="pc-02", ancestor_ous=["ou=workstations", "ou=floor2,ou=workstations"])
        res = evaluate_gpo(
            host="PC-02",
            user="",
            computer=comp,
            user_principal=ADPrincipal(name=""),
            policies=policies,
            links=links,
        )
        apps = {a["id"]: a["state"] for a in res["rules"]["flatpak_apps"]}
        self.assertEqual(
            apps,
            {
                "org.libreoffice.LibreOffice": "install",
                "org.gimp.GIMP": "absent",
                "org.inkscape.Inkscape": "install",
            },
        )

    def test_evaluate_from_sysvol_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "policies").mkdir()
            (base / "policies" / "base.json").write_text(
                json.dumps({"name": "Base", "scope": "machine", "rules": {"disable_tty": True}}),
                encoding="utf-8",
            )
            (base / "links.json").write_text(
                json.dumps([{"gpo_id": "base", "target_type": "ou", "target_id": "ou=workstations", "enabled": True}]),
                encoding="utf-8",
            )
            res = evaluate_from_sysvol(
                sysvol_gpo_dir=base,
                host="PC-10",
                user="",
                computer=ADPrincipal(name="pc-10", ancestor_ous=["ou=workstations"]),
                user_principal=ADPrincipal(name=""),
            )
            self.assertEqual(res["policy"], "Base")
            self.assertTrue(res["rules"]["disable_tty"])

    def test_sudo_groups_machine_only_precedence_and_sanitization(self) -> None:
        """sudo_groups is Machine-only, guarded by sudo_groups_enabled, and rejects injection chars."""
        policies = {
            "m-root": {
                "name": "Root Sudo",
                "scope": "machine",
                "rules": {
                    "sudo_groups_enabled": True,
                    "sudo_groups": [
                        "Domain Admins",
                        {"group": "IT-Support", "nopasswd": False},
                        {"group": "bad\nroot ALL=ALL", "nopasswd": True},
                        {"group": "-invalid", "nopasswd": True},
                    ],
                },
            },
            "m-leaf-override": {
                "name": "Leaf Sudo Override",
                "scope": "machine",
                "rules": {
                    "sudo_groups_enabled": True,
                    "sudo_groups": [
                        {"group": "IT-Support", "nopasswd": True},
                        {"group": "Linux Ops", "nopasswd": False},
                    ],
                },
            },
            "m-leaf-disable": {
                "name": "Leaf Sudo Disable",
                "scope": "machine",
                "rules": {
                    "sudo_groups_enabled": False,
                },
            },
            "u-evil": {
                "name": "User GPO Attempt",
                "scope": "user",
                "rules": {
                    "sudo_groups_enabled": True,
                    "sudo_groups": [{"group": "Domain Users", "nopasswd": True}],
                },
            },
        }
        comp = ADPrincipal(name="wkst-01", ancestor_ous=["ou=workstations", "ou=lab1,ou=workstations"])
        usr = ADPrincipal(name="alice", ancestor_ous=["ou=users"])

        # 1. Machine root + leaf override + user attempt (user GPO ignored!)
        res = evaluate_gpo(
            host="WKST-01",
            user="alice",
            computer=comp,
            user_principal=usr,
            policies=policies,
            links=[
                {"gpo_id": "m-root", "target_type": "ou", "target_id": "ou=workstations", "enabled": True},
                {"gpo_id": "m-leaf-override", "target_type": "ou", "target_id": "ou=lab1,ou=workstations", "enabled": True},
                {"gpo_id": "u-evil", "target_type": "ou", "target_id": "ou=users", "enabled": True},
            ],
        )
        self.assertTrue(res["rules"]["sudo_groups_enabled"])
        by_grp = {g["group"]: g["nopasswd"] for g in res["rules"]["sudo_groups"]}
        self.assertEqual(by_grp, {"Domain Admins": False, "IT-Support": True, "Linux Ops": False})

        # 2. Leaf machine GPO with sudo_groups_enabled=False clears parent sudo_groups
        res_off = evaluate_gpo(
            host="WKST-01",
            user="alice",
            computer=comp,
            user_principal=usr,
            policies=policies,
            links=[
                {"gpo_id": "m-root", "target_type": "ou", "target_id": "ou=workstations", "enabled": True},
                {"gpo_id": "m-leaf-disable", "target_type": "ou", "target_id": "ou=lab1,ou=workstations", "enabled": True},
            ],
        )
        self.assertFalse(res_off["rules"]["sudo_groups_enabled"])
        self.assertNotIn("sudo_groups", res_off["rules"])

    def test_printers_machine_only_precedence_and_uri_validation(self) -> None:
        """printers GPO is Machine-only, validates IPP/socket/LPD URIs, handles absent & master disable."""
        policies = {
            "m-base": {
                "name": "Base Printers",
                "scope": "machine",
                "rules": {
                    "printers_enabled": True,
                    "printers": [
                        {"name": "Office_HP", "uri": "ipp://10.10.0.50/ipp/print", "location": "Floor 1", "default": True},
                        {"name": "Lab_Canon", "uri": "ipps://print.ad.internal/printers/canon", "default": False},
                        {"name": "Bad Queue;rm", "uri": "ipp://10.10.0.50/ipp/print"},
                        {"name": "BadUri", "uri": "file:///etc/passwd"},
                    ],
                },
            },
            "m-leaf": {
                "name": "Lab Override",
                "scope": "machine",
                "rules": {
                    "printers_enabled": True,
                    "printers": [
                        {"name": "Office_HP", "state": "absent"},
                        {"name": "Lab_Canon", "uri": "ipps://print.ad.internal/printers/canon", "default": True},
                    ],
                },
            },
            "u-attempt": {
                "name": "User Attempt",
                "scope": "user",
                "rules": {
                    "printers_enabled": True,
                    "printers": [{"name": "Evil_Prn", "uri": "ipp://10.10.0.99/ipp/print"}],
                },
            },
        }
        comp = ADPrincipal(name="wkst-01", ancestor_ous=["ou=workstations", "ou=lab1,ou=workstations"])
        usr = ADPrincipal(name="alice", ancestor_ous=["ou=users"])
        res = evaluate_gpo(
            host="WKST-01",
            user="alice",
            computer=comp,
            user_principal=usr,
            policies=policies,
            links=[
                {"gpo_id": "m-base", "target_type": "ou", "target_id": "ou=workstations", "enabled": True},
                {"gpo_id": "m-leaf", "target_type": "ou", "target_id": "ou=lab1,ou=workstations", "enabled": True},
                {"gpo_id": "u-attempt", "target_type": "ou", "target_id": "ou=users", "enabled": True},
            ],
        )
        self.assertEqual(len(res["rules"]["printers"]), 1)
        self.assertEqual(res["rules"]["printers"][0]["name"], "Lab_Canon")
        self.assertTrue(res["rules"]["printers"][0]["default"])


if __name__ == "__main__":
    unittest.main()
