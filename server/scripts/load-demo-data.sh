#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Opt-in demonstration dataset loader for linux-ad-gpo test VMs (Odoo-style).
# Tags every created AD/GPO object with '[linux-ad-gpo-demo]' so '--clean' removes ONLY demo data.
#
# Usage:
#   sudo ./server/scripts/load-demo-data.sh [--profile corporate|education] [--yes]
#   sudo ./server/scripts/load-demo-data.sh --clean [--yes]
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
CONF_FILE="${LINUX_AD_GPO_CONF:-/etc/linux-ad-gpo/server.conf}"

usage() {
    cat << 'EOF_USAGE'
Usage: sudo ./server/scripts/load-demo-data.sh [options]

Load opt-in demonstration OUs, groups, users, and starter GPOs onto a test DC.
Every created AD/GPO object is tagged '[linux-ad-gpo-demo]' so '--clean' removes
ONLY demo data without touching real production objects.

Options:
  --profile <name>   Template under examples/ou-templates/ (corporate|education; default: corporate)
  --clean            Remove all objects tagged '[linux-ad-gpo-demo]' from AD and SYSVOL
  --yes, -y          Skip interactive confirmation prompt
  -h, --help         Show this help and exit

Examples:
  sudo ./server/scripts/load-demo-data.sh --profile corporate
  sudo ./server/scripts/load-demo-data.sh --profile education --yes
  sudo ./server/scripts/load-demo-data.sh --clean --yes

See also: man linux-ad-gpo(8)
EOF_USAGE
}

PROFILE="corporate"
CLEAN_MODE=0
AUTO_YES=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --profile) PROFILE="${2:-corporate}"; shift 2 ;;
        --profile=*) PROFILE="${1#*=}"; shift ;;
        --clean) CLEAN_MODE=1; shift ;;
        --yes|-y) AUTO_YES=1; shift ;;
        *) echo "Unknown flag: $1 (try --help)" >&2; exit 2 ;;
    esac
done

[ "${EUID:-$(id -u)}" -eq 0 ] || { echo "Run as root (sudo)." >&2; exit 1; }
[ -f /var/lib/samba/private/sam.ldb ] || { echo "Samba AD DC not provisioned yet." >&2; exit 1; }

DOMAIN="ad.example.internal"
if [ -r "$CONF_FILE" ]; then
    # shellcheck source=/dev/null
    source "$CONF_FILE"
fi
SYSVOL_GPO_DIR="/var/lib/samba/sysvol/${DOMAIN}/linux-gpo"
DEMO_TAG="[linux-ad-gpo-demo]"

confirm_opt_in() {
    local prompt="$1"
    [ "$AUTO_YES" = "1" ] && return 0
    local ans=""
    printf '%s [y/N]: ' "$prompt"
    IFS= read -r ans || true
    case "$ans" in
        y|Y|yes|YES|s|S|si|SI) return 0 ;;
        *) echo "Cancelled."; exit 0 ;;
    esac
}

if [ "$CLEAN_MODE" = "1" ]; then
    confirm_opt_in "Remove all objects tagged '${DEMO_TAG}' from AD and SYSVOL?"
    echo "==> Cleaning demo GPOs and links..."
    rm -f "${SYSVOL_GPO_DIR}"/policies/demo-*.json
    if [ -f "${SYSVOL_GPO_DIR}/links.json" ]; then
        python3 - "${SYSVOL_GPO_DIR}/links.json" << 'PYCLEAN'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
links = json.loads(p.read_text(encoding="utf-8"))
links = [l for l in links if not str(l.get("gpo_id", "")).startswith("demo-")]
p.write_text(json.dumps(links, indent=2) + "\n", encoding="utf-8")
PYCLEAN
    fi
    echo "==> Cleaning demo AD users, groups, and OUs tagged '${DEMO_TAG}'..."
    python3 - "$DEMO_TAG" << 'PYADCLEAN'
import subprocess, sys
tag = sys.argv[1]
def q(flt, attr):
    out = subprocess.run(["ldbsearch", "-H", "/var/lib/samba/private/sam.ldb", flt, attr], capture_output=True, text=True).stdout
    vals = []
    for line in out.splitlines():
        if line.lower().startswith(attr.lower() + ": "):
            vals.append(line.split(": ", 1)[1].strip())
    return vals
for u in q(f"(&(objectClass=user)(!(objectClass=computer))(description=*{tag}*))", "sAMAccountName"):
    subprocess.run(["samba-tool", "user", "delete", u], check=False)
for g in q(f"(&(objectClass=group)(description=*{tag}*))", "cn"):
    subprocess.run(["samba-tool", "group", "delete", g], check=False)
ous = sorted(q(f"(&(objectClass=organizationalUnit)(description=*{tag}*))", "dn"), key=lambda d: d.count(","), reverse=True)
for dn in ous:
    rel = ",".join(p for p in dn.split(",") if not p.upper().startswith("DC="))
    subprocess.run(["samba-tool", "ou", "delete", rel], check=False)
PYADCLEAN
    echo "==> Demo data cleanup complete."
    exit 0
fi

TEMPLATE="${REPO_ROOT}/examples/ou-templates/${PROFILE}.json"
[ -r "$TEMPLATE" ] || { echo "Template not found: ${TEMPLATE}" >&2; exit 1; }

confirm_opt_in "Load '${PROFILE}' demo OUs, groups, users, and starter GPOs (removable with --clean)?"

echo "==> Applying demo template '${PROFILE}' (${TEMPLATE})..."
python3 - "$TEMPLATE" "$SYSVOL_GPO_DIR" "$DEMO_TAG" << 'PYLOAD'
import json, subprocess, sys, time
from pathlib import Path

tpl = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sysvol = Path(sys.argv[2])
tag = sys.argv[3]

def run(cmd):
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

for ou in tpl.get("ous", []):
    rel = ou["rel_dn"]
    desc = f"{ou.get('description', '')} {tag}".strip()
    run(["samba-tool", "ou", "create", rel, f"--description={desc}"])

for grp in tpl.get("groups", []):
    desc = f"{grp.get('description', '')} {tag}".strip()
    cmd = ["samba-tool", "group", "add", grp["name"], f"--description={desc}"]
    if grp.get("ou_rel"):
        cmd.append(f"--groupou={grp['ou_rel']}")
    run(cmd)

for usr in tpl.get("demo_users", []):
    desc = f"{usr.get('description', '')} {tag}".strip()
    cmd = [
        "samba-tool", "user", "create", usr["username"], usr["password"],
        f"--given-name={usr.get('given_name', '')}",
        f"--surname={usr.get('surname', '')}",
        f"--description={desc}",
    ]
    if usr.get("ou_rel"):
        cmd.append(f"--userou={usr['ou_rel']}")
    run(cmd)
    run(["samba-tool", "user", "setexpiry", usr["username"], "--noexpiry"])
    for g in usr.get("groups", []):
        run(["samba-tool", "group", "addmembers", g, usr["username"]])

pol_dir = sysvol / "policies"
pol_dir.mkdir(parents=True, exist_ok=True)
links_file = sysvol / "links.json"
links = json.loads(links_file.read_text(encoding="utf-8")) if links_file.is_file() else []
existing_pairs = {(l.get("target_type"), l.get("target_id"), l.get("gpo_id")) for l in links}

for gpo in tpl.get("demo_gpos", []):
    gid = gpo["id"]
    (pol_dir / f"{gid}.json").write_text(
        json.dumps({"name": gpo["name"], "scope": gpo["scope"], "rules": gpo["rules"]}, indent=2) + "\n",
        encoding="utf-8",
    )

ts = int(time.time() * 1000)
for idx, lnk in enumerate(tpl.get("demo_links", []), start=1):
    pair = (lnk["target_type"], lnk["target_id"].lower(), lnk["gpo_id"])
    if pair not in existing_pairs:
        links.append({
            "id": f"lnk-demo-{ts + idx}",
            "target_type": lnk["target_type"],
            "target_id": lnk["target_id"].lower(),
            "target_label": lnk.get("target_label") or lnk["target_id"],
            "gpo_id": lnk["gpo_id"],
            "enabled": True,
        })
links_file.write_text(json.dumps(links, indent=2) + "\n", encoding="utf-8")
PYLOAD

echo "==> Demo data ('${PROFILE}') loaded! Remove anytime with: sudo $0 --clean"
