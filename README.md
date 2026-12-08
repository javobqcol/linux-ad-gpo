# linux-ad-gpo

> **Enterprise-grade, open-source Samba 4 Active Directory + KDE Plasma 6 GPO management platform for multi-distro Linux fleets.**
>
> *Versión en español: [README.es.md](README.es.md)*

## What It Provides

- **Samba 4 Active Directory DC** on Debian 13 (Chrony NTP, internal CA/TLS, primary DC + optional secondary DC HA).
- **Real AD DN/OU GPO Engine (`linux-ad-gpo-api`):** Evaluates nested OUs, groups, and objects (`Machine -> User`) directly against `sam.ldb` + `SYSVOL`, with client offline caching and audit logging.
- **Cockpit Management UI (EN / ES):** Neutral web plugins for Active Directory administration (`ad-directory`) and KDE Plasma 6 / system / browser / Flatpak policies (`plasma-gpo`).
- **Multi-Distro Client Orchestrator:** Supports Arch Linux, Fedora KDE, Debian/Kubuntu KDE, and openSUSE Leap/Tumbleweed KDE with non-destructive, reversible Kiosk overlays.
- **Open Extension Platform ([Extension Contract v1](docs/CONTRACT-V1.md)):** Extensible via server `extensions.d/`, scoped `tokens.d/`, `/api/v1/*`, and client `*.d/` hooks (first official extension: `labwatch`).

## Current Status

Under active v2.0 development — see [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) for current milestone progress and [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) for the extension specification.

## License

GNU General Public License v3.0 or later ([LICENSE](LICENSE)).
