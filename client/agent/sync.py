# SPDX-License-Identifier: GPL-3.0-or-later
"""Main entry point for linux-ad-gpo workstation agent.

Modes:
  sync.py                      Full GPO sync (timer / systemd service under flock)
  sync.py --pam                Fast login PAM hook (before Plasma starts)
  sync.py --merge-firefox      Merge /run/linux-ad-gpo/firefox-policies.d/*.json
  sync.py --flatpak            Run declarative Flatpak worker
  sync.py --check-usb <user>   Polkit USB helper reading /run/linux-ad-gpo/state/<uid>.json
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

from .api_client import CoreApiClient
from .avatar import sync_user_avatar
from .backup_client import sync_folder_backup_https
from .browsers import apply_browser_policies, merge_firefox_dropins, sync_user_nss_ca
from .config import AgentConfig
from .flatpak_worker import run_flatpak_worker, write_flatpak_desired_if_changed
from .folder_redirection import XDG_FOLDER_MAP, _parse_user_dirs, _resolve_local_xdg_dir, sync_folder_redirection
from .gnome_dconf import sync_gnome_dconf
from .inventory_report import build_inventory_payload, write_sddm_hw_state
from .kiosk import sync_kde_kiosk_and_guards
from .printers import sync_printers
from .shares import sync_shared_resources
from .system_rules import (
    KIOSK_DESKTOP_LOCK_RULES,
    apply_plasma_wallpaper,
    apply_sddm_theme_style,
    apply_system_rules,
    apply_user_system_rules_live,
    cleanup_cached_wallpapers,
    clear_legacy_lockscreen_wallpaper,
    download_cached_wallpaper,
    revert_plasma_wallpaper,
    sync_sddm_wallpaper,
)


def detect_active_session() -> tuple[str, int]:
    """Return (username, uid) of active graphical/domain user, or ('', 0)."""
    fallback_u, fallback_uid = "", 0
    try:
        out = subprocess.check_output(["loginctl", "list-sessions", "--no-legend"], text=True, stderr=subprocess.DEVNULL, timeout=3)
    except Exception:
        return "", 0

    for line in out.splitlines():
        parts = line.split()
        if not parts or not parts[0].isdigit():
            continue
        sid = parts[0]
        try:
            u = subprocess.check_output(["loginctl", "show-session", sid, "-p", "Name", "--value"], text=True, stderr=subprocess.DEVNULL, timeout=2).strip()
            uid_s = subprocess.check_output(["loginctl", "show-session", sid, "-p", "User", "--value"], text=True, stderr=subprocess.DEVNULL, timeout=2).strip()
            active = subprocess.check_output(["loginctl", "show-session", sid, "-p", "Active", "--value"], text=True, stderr=subprocess.DEVNULL, timeout=2).strip()
            uid = int(uid_s)
        except Exception:
            continue
        if not u or u in ("sddm", "plasmalogin", "gdm", "gdm-greeter") or uid < 1000:
            continue
        if not fallback_u:
            fallback_u, fallback_uid = u, uid
        if active == "yes" and uid >= 10000:
            return u, uid
        if active == "yes" and not fallback_u:
            fallback_u, fallback_uid = u, uid
    return fallback_u, fallback_uid


def run_pam_mode(config: AgentConfig) -> int:
    if os.environ.get("PAM_TYPE", "open_session") != "open_session":
        return 0
    user = (os.environ.get("PAM_USER") or "").strip()
    if not user or user in ("root", "sddm", "plasmalogin", "gdm", "gdm-greeter"):
        return 0
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return 0
    if pw.pw_uid < 1000:
        return 0

    client = CoreApiClient(config)
    gpo, _err = client.fetch_gpo(config.hostname_short, user, timeout=2.0)
    if gpo and isinstance(gpo.get("rules"), dict):
        sync_kde_kiosk_and_guards(
            config,
            uid=pw.pw_uid,
            gid=pw.pw_gid,
            username=user,
            rules=gpo["rules"],
            pam_mode=True,
            rules_hash=str(gpo.get("rules_hash") or ""),
        )
    subprocess.run(["systemctl", "start", "--no-block", "linux-ad-gpo-sync.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return 0


def list_domain_session_uids() -> list[int]:
    """Return UIDs >= 10000 (AD domain users) with active logind sessions."""
    uids: list[int] = []
    try:
        out = subprocess.check_output(
            ["loginctl", "list-sessions", "--no-legend"],
            text=True, stderr=subprocess.DEVNULL, timeout=3,
        )
    except Exception:
        return uids
    for line in out.splitlines():
        parts = line.split()
        if not parts or not parts[0].isdigit():
            continue
        try:
            uid = int(
                subprocess.check_output(
                    ["loginctl", "show-session", parts[0], "-p", "User", "--value"],
                    text=True, stderr=subprocess.DEVNULL, timeout=2,
                ).strip()
            )
        except Exception:
            continue
        if uid >= 10000 and uid not in uids:
            uids.append(uid)
    return uids


def enforce_host_quarantine(config: AgentConfig, *, sss_db_dir: str | Path = "/var/lib/sss/db") -> dict[str, object]:
    """Enforce real quarantine when AD computer account is disabled.

    1. Terminates active AD domain user sessions (UID >= 10000; preserves local admin < 10000).
    2. Wipes SSSD offline credential cache (cache_*.ldb) so offline logins cannot succeed.
    3. Clears cached GPO files so stale policies do not linger.
    """
    marker = Path(config.run_dir) / "quarantined"
    already = marker.is_file()

    kicked: list[int] = []
    for uid in list_domain_session_uids():
        subprocess.run(
            ["loginctl", "terminate-user", str(uid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
        )
        kicked.append(uid)

    wiped_files: list[str] = []
    if not already:
        subprocess.run(["systemctl", "stop", "sssd.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
        db_path = Path(sss_db_dir)
        if db_path.is_dir():
            for cf in db_path.glob("cache_*.ldb"):
                try:
                    cf.unlink()
                    wiped_files.append(cf.name)
                except OSError:
                    pass
        subprocess.run(["systemctl", "start", "sssd.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)

        cache_path = Path(config.cache_dir)
        if cache_path.is_dir():
            for gf in cache_path.glob("gpo-*.json"):
                gf.unlink(missing_ok=True)

        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("quarantined\n", encoding="utf-8")

    return {"kicked_uids": kicked, "wiped_sss_cache": wiped_files, "first_enforcement": not already}


def _check_user_state_flag(config: AgentConfig, username: str, flag_key: str) -> int:
    """Exit 1 if resolved GPO state sets flag_key=True for username, else 0."""
    if not username or username == "root":
        return 0
    try:
        uid = pwd.getpwnam(username).pw_uid
    except KeyError:
        return 0
    if uid < 1000:
        return 0
    state_file = config.state_dir / f"{uid}.json"
    if not state_file.is_file():
        return 0
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return 1 if data.get(flag_key) is True else 0
    except Exception:
        return 0


def run_check_usb(config: AgentConfig, username: str) -> int:
    """Exit 1 if resolved GPO state blocks USB storage for username, else 0."""
    return _check_user_state_flag(config, username, "block_usb_storage")


def run_check_network(config: AgentConfig, username: str) -> int:
    """Exit 1 if resolved GPO state blocks NetworkManager control for username, else 0."""
    return _check_user_state_flag(config, username, "block_network")


def _run_folder_backups(config: AgentConfig, uid: int, gid: int, username: str, uhome: str, rules: dict) -> None:
    """Run zero-shell compressed HTTPS backup/restore for configured XDG folders."""
    if rules.get("folder_backup_enabled") is not True or not config.api_urls:
        return
    tok_path = Path(config.token_file)
    api_tok = tok_path.read_text(encoding="utf-8", errors="ignore").strip() if tok_path.is_file() else ""
    raw_bf = rules.get("folder_backup_folders") if isinstance(rules.get("folder_backup_folders"), list) else []
    bf_codes = [str(f).strip().upper() for f in raw_bf if str(f).strip().upper() in XDG_FOLDER_MAP]
    if not api_tok or not bf_codes:
        return
    home_p = Path(uhome)
    ud_file = home_p / ".config" / "user-dirs.dirs"
    # Wait for xdg-user-dirs-update to create user-dirs.dirs on a fresh login so we never
    # create stray English ~/Desktop or ~/Documents dirs on localized (e.g. Spanish) homes.
    if not ud_file.is_file():
        return
    ud_map = _parse_user_dirs(ud_file.read_text(encoding="utf-8", errors="ignore"))
    if not ud_map:
        return
    for fcode in bf_codes:
        xdg_k, canon_name = XDG_FOLDER_MAP[fcode]
        loc_dir = _resolve_local_xdg_dir(home_p, ud_map, xdg_k, canon_name)
        sync_folder_backup_https(
            server_url=config.api_urls[0],
            token=api_tok,
            ca_cert=config.ca_cert,
            username=username,
            folder_name=canon_name,
            local_dir=loc_dir,
            state_dir=config.cache_dir,
            host=config.hostname_short,
            uid=uid,
            gid=gid,
        )


def run_full_sync(config: AgentConfig) -> int:
    run_dir = Path(config.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(run_dir, 0o755)
    lock_fh = open(run_dir / "sync.lock", "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0

    try:
        write_sddm_hw_state(config)
        cur_user, cur_uid = detect_active_session()
        client = CoreApiClient(config)
        gpo, err = client.fetch_gpo(config.hostname_short, cur_user, timeout=4.0)

        policies: list[str] = []
        rules_hash = ""
        ok = False

        if gpo and gpo.get("host_quarantined") is True:
            enforce_host_quarantine(config)
            inv_payload = build_inventory_payload(
                config,
                active_user="",
                policies=["QUARANTINED (AD Disabled)"],
                rules_hash=str(gpo.get("rules_hash") or ""),
                ok=True,
                error="host_quarantined",
            )
            client.post_inventory(inv_payload)
            return 0

        if gpo and not gpo.get("from_cache"):
            (Path(config.run_dir) / "quarantined").unlink(missing_ok=True)

        if gpo and isinstance(gpo.get("rules"), dict):
            ok = not bool(gpo.get("from_cache"))
            rules = gpo["rules"]
            policies = gpo.get("policies") if isinstance(gpo.get("policies"), list) else []
            rules_hash = str(gpo.get("rules_hash") or "")

            # Prioritize compressed HTTPS backup restore/sync before slow wallpapers/printers/shares
            # so a replacement workstation populates user folders immediately after login.
            if cur_uid >= 1000 and cur_user:
                try:
                    _pw_fast = pwd.getpwnam(cur_user)
                    _uhome_fast, _ugid_fast = _pw_fast.pw_dir or f"/home/{cur_user}", _pw_fast.pw_gid
                except KeyError:
                    _uhome_fast, _ugid_fast = f"/home/{cur_user}", cur_uid
                if os.path.isdir(_uhome_fast):
                    _run_folder_backups(config, cur_uid, _ugid_fast, cur_user, _uhome_fast, rules)

            apply_browser_policies(config, rules)
            sys_result = apply_system_rules(rules)
            sync_printers(config, rules)

            # SDDM login wallpaper + greeter layout & scaling (zero tattooing on disabled / unset / unlinked, R-04 & R-10)
            sddm_enabled = bool(rules.get("sddm_login_wallpaper") is True and rules.get("sddm_login_wallpaper_path"))
            sddm_changed = apply_sddm_theme_style(
                config.sddm_theme_dir,
                rules.get("sddm_theme_style"),
                bg_fit=rules.get("sddm_login_wallpaper_fit") if sddm_enabled else None,
            )
            sddm_wp_local, sddm_wp_hash = "", ""
            if sddm_enabled:
                sddm_wp_local, sddm_wp_hash = download_cached_wallpaper(
                    config, client, str(rules["sddm_login_wallpaper_path"]), "gpo-sddm"
                )
            if (not sddm_enabled or sddm_wp_local) and sync_sddm_wallpaper(
                config.backgrounds_dir,
                enabled=sddm_enabled,
                wp_local=sddm_wp_local,
                wp_hash=sddm_wp_hash,
            ):
                sddm_changed = True
            if sddm_changed and cur_uid < 1000:
                subprocess.run(["systemctl", "try-restart", "sddm.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

            # Lockscreen wallpaper (reversible XDG overlay via kiosk.py; clean up any legacy tattoo, R-04)
            lock_wp = ""
            if rules.get("lockscreen_wallpaper") is True and rules.get("lockscreen_wallpaper_path"):
                lock_wp, _ = download_cached_wallpaper(config, client, str(rules["lockscreen_wallpaper_path"]), "gpo-lockscreen")
            else:
                cleanup_cached_wallpapers(config.backgrounds_dir, "gpo-lockscreen")
            clear_legacy_lockscreen_wallpaper(Path("/etc/xdg/kscreenlockerrc"), 0, 0)

            # Desktop wallpaper cache (shared between KDE Plasma and GNOME dconf backends)
            desktop_wp_local, desktop_wp_hash = "", ""
            desktop_wp_enabled = bool(rules.get("desktop_wallpaper") is True and rules.get("desktop_wallpaper_path"))
            if desktop_wp_enabled:
                desktop_wp_local, desktop_wp_hash = download_cached_wallpaper(
                    config, client, str(rules["desktop_wallpaper_path"]), "gpo-desktop"
                )
            else:
                cleanup_cached_wallpapers(config.backgrounds_dir, "gpo-desktop")

            # Native GNOME dconf backend (automatic no-op on pure KDE machines)
            sync_gnome_dconf(
                rules,
                desktop_wallpaper_path=desktop_wp_local,
                lockscreen_wallpaper_path=lock_wp,
            )

            # Trigger async Flatpak worker if Machine Flatpak spec changed
            if write_flatpak_desired_if_changed(config, rules):
                subprocess.run(["systemctl", "start", "--no-block", "linux-ad-gpo-flatpak.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

            # Per-user rules
            if cur_uid >= 1000 and cur_user:
                try:
                    pw = pwd.getpwnam(cur_user)
                    uhome, ugid = pw.pw_dir or f"/home/{cur_user}", pw.pw_gid
                except KeyError:
                    uhome, ugid = f"/home/{cur_user}", cur_uid

                sync_kde_kiosk_and_guards(
                    config,
                    uid=cur_uid,
                    gid=ugid,
                    username=cur_user,
                    rules=rules,
                    pam_mode=False,
                    rules_hash=rules_hash,
                    lockscreen_wallpaper_path=lock_wp,
                    lockscreen_wallpaper_fit=str(rules.get("lockscreen_wallpaper_fit") or ""),
                )

                if os.path.isdir(uhome):
                    sync_user_nss_ca(config.ca_cert, uhome, cur_uid, ugid)
                    clear_legacy_lockscreen_wallpaper(Path(uhome) / ".config" / "kscreenlockerrc", cur_uid, ugid)

                    apply_user_system_rules_live(
                        config,
                        uid=cur_uid,
                        gid=ugid,
                        username=cur_user,
                        uhome=uhome,
                        sys_result=sys_result,
                    )

                    kiosk_desktop_locked = any(rules.get(k) is True for k in KIOSK_DESKTOP_LOCK_RULES)
                    if desktop_wp_local:
                        apply_plasma_wallpaper(
                            config, cur_uid, ugid, cur_user, uhome, desktop_wp_local, desktop_wp_hash,
                            kiosk_locked=kiosk_desktop_locked,
                            fit_mode=rules.get("desktop_wallpaper_fit"),
                        )
                    elif not desktop_wp_enabled:
                        revert_plasma_wallpaper(config, cur_uid, ugid, cur_user, uhome)

                    sync_shared_resources(
                        config, uid=cur_uid, gid=ugid, username=cur_user, uhome=uhome,
                        shared_list=rules.get("shared_resources") or [],
                    )

                    sync_folder_redirection(
                        config, uid=cur_uid, gid=ugid, username=cur_user, uhome=uhome,
                        rules=rules,
                    )

                    sync_user_avatar(
                        config,
                        client,
                        uid=cur_uid,
                        gid=ugid,
                        username=cur_user,
                        uhome=uhome,
                        photo_sha=str(gpo.get("user_photo_sha256") or ""),
                        from_cache=bool(gpo.get("from_cache")),
                    )

        inv_payload = build_inventory_payload(
            config, active_user=cur_user, policies=policies, rules_hash=rules_hash, ok=ok, error=err,
        )
        client.post_inventory(inv_payload)
        return 0
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            lock_fh.close()
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="linux-ad-gpo-sync",
        description="linux-ad-gpo workstation policy synchronization agent (KDE Plasma 6 & GNOME).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  sudo linux-ad-gpo-sync                     Run full GPO sync immediately\n"
            "  sudo linux-ad-gpo-sync --merge-firefox     Re-merge /run/linux-ad-gpo/firefox-policies.d/*.json\n"
            "  sudo linux-ad-gpo-sync --flatpak           Run declarative Flatpak install/remove worker\n"
            "  linux-ad-gpo-sync --check-usb alice        Exit 1 if USB storage is blocked for 'alice', else 0\n\n"
            "See also: man linux-ad-gpo(8)"
        ),
    )
    parser.add_argument("--config", default=None, help="Path to agent.conf (default: /etc/linux-ad-gpo/agent.conf)")
    parser.add_argument("--pam", action="store_true", help="Fast PAM open_session hook (runs before graphical session)")
    parser.add_argument("--merge-firefox", action="store_true", help="Merge firefox-policies.d/*.json drop-ins into policies.json")
    parser.add_argument("--flatpak", action="store_true", help="Run declarative Flatpak worker")
    parser.add_argument("--sddm-hw", action="store_true", help="Write /run/linux-ad-gpo/sddm-hw.json for SDDM greeter")
    parser.add_argument("--check-usb", metavar="USER", default=None, help="Check Polkit USB storage policy for USER (exit 1=blocked, 0=allowed)")
    parser.add_argument("--check-network", metavar="USER", default=None, help="Check Polkit NetworkManager policy for USER (exit 1=blocked, 0=allowed)")
    args = parser.parse_args()

    cfg = AgentConfig.from_file(args.config)
    if args.merge_firefox:
        merge_firefox_dropins(cfg.firefox_dropin_dir, cfg.firefox_policy_dirs)
        return 0
    if args.sddm_hw:
        write_sddm_hw_state(cfg)
        return 0
    if args.flatpak:
        run_flatpak_worker(cfg)
        return 0
    if args.check_usb is not None:
        return run_check_usb(cfg, args.check_usb)
    if args.check_network is not None:
        return run_check_network(cfg, args.check_network)
    if args.pam:
        return run_pam_mode(cfg)
    return run_full_sync(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
