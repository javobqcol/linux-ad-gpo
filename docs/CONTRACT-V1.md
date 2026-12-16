# Extension Contract v1 (`linux-ad-gpo`)

- **Contract Version:** `1.0`
- **Status:** Draft v1.0 (normative baseline for `linux-ad-gpo` v2.0 and all extensions)
- **Dependency Direction:** `extension -> linux-ad-gpo` (strictly unidirectional; `linux-ad-gpo` never references any specific extension).

---

## 1. Server-Side Contract

### 1.1 Standard Filesystem Paths & Permissions

| Path | Owner / Mode | Description |
|---|---|---|
| `/etc/linux-ad-gpo/server.conf` | `root:linux-ad-gpo` `0640` | Read-only domain discovery config for extensions. |
| `/etc/linux-ad-gpo/pki/ca.pem` | `root:root` `0644` | Internal domain CA certificate (reusable by extensions for HTTPS). |
| `/etc/linux-ad-gpo/tokens.d/<id>.json` | `root:linux-ad-gpo` `0640` | Scoped API tokens (stored as SHA-256 hashes). |
| `/etc/linux-ad-gpo/extensions.d/<ext-id>.json` | `root:linux-ad-gpo` `0644` | Optional extension registration manifests. |
| `/var/lib/samba/sysvol/<DOMAIN>/linux-gpo/` | `root:root` `0755` | Replicated policy store (`policies/*.json`, `links.json`). |
| `/var/lib/linux-ad-gpo/inventory/` | `root:linux-ad-gpo` `0750` | Host inventory JSON files (`<HOST>.json`). |
| `/var/log/linux-ad-gpo/audit.jsonl` | `root:linux-ad-gpo` `0640` | Structured JSONL audit log. |

### 1.2 Discovery File Format (`/etc/linux-ad-gpo/server.conf`)

Key-value shell-safe file:

```ini
CONTRACT_VERSION="1.0"
ORG_NAME="Example Corp"
DOMAIN="ad.example.internal"
REALM="AD.EXAMPLE.INTERNAL"
WORKGROUP="EXAMPLE"
DC_HOSTNAME="dc01"
DC_SERVERS="dc01.ad.example.internal"
SERVER_IP="192.168.10.10"
GPO_API_PORT="8760"
GPO_API_TLS="1"
LOCALE="en_US.UTF-8"
TIMEZONE="UTC"
KEYMAP_CONSOLE="us"
KEYMAP_X11="us"
```

### 1.3 Scoped Tokens (`/etc/linux-ad-gpo/tokens.d/<id>.json`)

Requests authenticate with header `X-API-Token: <plaintext-token>` (validated via `hmac.compare_digest` against `sha256` hex digest). Loopback (`127.0.0.1` / `::1`) is authorized for local root-owned Cockpit backends.

```json
{
  "id": "ext-example",
  "role": "extension:read",
  "token_sha256": "<64-hex-sha256>",
  "created_at": "2026-12-07T00:00:00Z",
  "enabled": true
}
```

Supported roles:
- `agent`: workstation agents (`/api/v1/gpo`, `/api/v1/wallpapers/*`, `POST /api/v1/inventory`).
- `extension:read`: extensions reading directory/inventory/extensions metadata.
- `admin`: full read/write administrative access.

### 1.4 Extension Manifest (`/etc/linux-ad-gpo/extensions.d/<ext-id>.json`)

```json
{
  "id": "example-ext",
  "name": "Example Extension",
  "version": "1.0.0",
  "contract_version": "1.0",
  "description": "Short neutral description of what this extension provides.",
  "ui_url": "https://dc01.ad.example.internal:8443/",
  "health_url": "https://127.0.0.1:8443/api/v1/health"
}
```

### 1.5 Core HTTP(S) API (`/api/v1/*`, default port `8760/tcp`)

| Method & Path | Min Role | Response Summary |
|---|---|---|
| `GET /api/v1/health` | Public (LAN) | `{"ok": true, "contract_version": "1.0", "domain": "...", "dc_role": "primary", "samba_active": true}` |
| `GET /api/v1/extensions` | `extension:read` | `{"ok": true, "extensions": [ ...manifests ]}` |
| `GET /api/v1/gpo?host=<H>&user=<U>` | `agent` | `{"ok": true, "schema_version": 2, "host": "PC-01", "user": "jdoe", "policies": [...], "rules": {...}, "rules_hash": "sha256:...", "user_photo_sha256": "..."}` |
| `GET /api/v1/users/<username>/photo` | `agent` or `extension:read` | Binary AD `thumbnailPhoto` (`image/jpeg` or `image/png`) with `ETag` / `If-None-Match` (`304`), or `404` when unset. |
| `GET /api/v1/wallpapers/<file>?thumb=0\|1` | `agent` | Binary image (`image/jpeg`, `image/png`, `image/webp`) with optional thumbnail caching. |
| `POST /api/v1/inventory` | `agent` | Upserts host inventory JSON (`host`, `mac`, `ip`, `distro`, `agent_version`, `active_user`, `policies`, `flatpak_status`, `extensions`, `ok`, `error`, `timestamp`). |
| `GET /api/v1/inventory` | `extension:read` | `{"ok": true, "hosts": [ ...inventory records including MACs ]}` |
| `GET /api/v1/directory/ous` | `extension:read` | `{"ok": true, "ous": [{"dn": "...", "rel_dn": "...", "parent_dn": "...", "name": "..."}]}` |
| `GET /api/v1/directory/computers` | `extension:read` | `{"ok": true, "computers": [{"name": "...", "dn": "...", "ou_dn": "...", "ou_rel": "...", "dns_host": "...", "os": "...", "enabled": true}]}` |
| `GET /api/v1/directory/groups` | `extension:read` | `{"ok": true, "groups": [{"name": "...", "dn": "...", "ou_rel": "...", "members": [...]}]}` |

> **Direct AD Authentication:** Extensions that authenticate interactive users (such as standalone web portals) must bind directly against Samba AD (`ldaps://<DC>:636` or `ldap://` + StartTLS) and never forward user passwords through `linux-ad-gpo-api`.

---

## 2. Client-Side Extension Hooks (`*.d/` Convention)

`linux-ad-gpo` never modifies files owned by extensions, and extensions never edit core files directly. Composition happens through 5 deterministic drop-in hooks:

### 2.1 KDE Plasma 6 XDG Layers (`/etc/linux-ad-gpo/xdg-layers.d/*.conf`)

- `/etc/xdg/plasma-workspace/env/linux-ad-gpo-xdg.sh` (and `/etc/profile.d/linux-ad-gpo-xdg.sh`) reads `*.conf` in lexicographical order (`00-` highest priority, `99-` lowest).
- Each `.conf` file contains a single base directory template supporting `${USER}`, e.g.:
  - Core (`50-core.conf`): `/run/linux-ad-gpo/xdg/${USER}`
  - An override extension (`20-<ext>.conf`): `/run/<ext>/xdg/${USER}`
- The script prepends each resolved `<dir>` to `XDG_CONFIG_DIRS` and `<dir>/share` to `XDG_DATA_DIRS`.
- Extensions must never mutate `$HOME/.config/kdeglobals`; removing their overlay file under `/run/<ext>/xdg/$USER` cleanly restores the base GPO.

### 2.2 Browser Policies (Chrome / Chromium + Firefox Drop-ins)

- **Chrome / Chromium:** Native lexicographical merge in `/etc/opt/chrome/policies/managed/` and `/etc/chromium/policies/managed/`:
  - Core writes `10-linux-ad-gpo.json`.
  - Extensions write `20-<ext>.json` (or `{}` when inactive).
- **Firefox / Firefox ESR:** Because Firefox reads only a single `policies.json`, Core maintains `/run/linux-ad-gpo/firefox-policies.d/*.json` and provides `/usr/local/bin/linux-ad-gpo-merge-firefox`:
  - Core writes `10-core.json`; extensions write `20-<ext>.json` and invoke `linux-ad-gpo-merge-firefox`.
  - Higher numeric prefixes override conflicting keys; non-conflicting keys are preserved. The merged output is written atomically to `/etc/firefox/policies/policies.json` (and `/etc/firefox-esr/policies/policies.json` when present).

### 2.3 Application Execution Guards (`/run/linux-ad-gpo/guards/<USER>/<app>.<owner>`)

- Core installs non-destructive wrappers in `/usr/local/bin/` (`konsole`, `plasma-discover`, `systemsettings`).
- Each wrapper checks whether any file matching `/run/linux-ad-gpo/guards/${USER}/${APP}.*` exists:
  - Core owns `*.core`; an extension owns `*.<ext-id>`.
  - If one or more guard files exist, execution is blocked (if a guard file contains a single-line human message and `kdialog` is available, it may be displayed).
  - Removing `*.<ext-id>` restores access immediately unless `*.core` (or another guard) is still active.

### 2.4 Polkit Rule Ordering (`/etc/polkit-1/rules.d/`)

- Core installs `49-linux-ad-gpo-usb.rules`, which evaluates `/run/linux-ad-gpo/state/<uid>.json` (computed from resolved GPO rules — no hardcoded AD group names).
- Extensions that temporarily restrict USB or devices install `20-<ext>-usb.rules`, returning `polkit.Result.NO` only when actively denying, and `undefined` otherwise so evaluation falls through to Core (`49-*`) and system defaults.

### 2.5 Client Inventory Extension Snippets (`/run/linux-ad-gpo/inventory.d/<ext-id>.json`)

- Any extension agent on a workstation may atomically write a small JSON object (`<= 16 KiB`) to `/run/linux-ad-gpo/inventory.d/<ext-id>.json`.
- `linux-ad-gpo-agent` merges all valid snippets under `"extensions": { "<ext-id>": { ... } }` in its `POST /api/v1/inventory` payload.

---

## 3. GPO Evaluation Semantics (Core Guarantee)

`GET /api/v1/gpo?host=<H>&user=<U>` evaluates real Active Directory Distinguished Names (`sam.ldb`):

1. **Machine scope (`scope: "machine"`):** `Root OU -> ... -> Leaf OU -> Computer Group -> Computer`
2. **User scope (`scope: "user"`):** `Root OU -> ... -> Leaf OU -> User Group -> User`

Later rules override earlier rules. List-based resources (`shared_resources`, `logon_scripts`, `flatpak_apps`) merge by item key and support explicit disable/remove/unset states so child OUs or specific groups can cleanly override parent GPOs.
