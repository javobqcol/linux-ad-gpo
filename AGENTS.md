# AGENTS.md — `linux-ad-gpo`

> Read this file and [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) **first** whenever starting or resuming work (especially when switching between desktop and laptop).

## Mission & Boundaries

`linux-ad-gpo` is an open-source, enterprise-grade, **100 % neutral and domain-agnostic** platform for managing Linux desktop fleets (KDE Plasma 6 across Arch Linux, Fedora KDE, Debian/Kubuntu, and openSUSE) joined to Samba 4 Active Directory.

### Hard Rules

1. **Zero downstream coupling:** Never reference `aulawatch`, classrooms, schools, teachers, or students anywhere in core code, default OUs, paths, wrappers, or API schemas. Education templates live strictly under `examples/`.
2. **Extensibility by contract:** All integrations with external extensions (e.g., classroom tools, remote support, CMDB, SIEM) must go exclusively through [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) — server `extensions.d/`, `tokens.d/`, `/api/v1/*`, and client `*.d/` hooks.
3. **Agreement before big changes:** Always align with the maintainer before starting a new milestone or modifying the shared contract.
4. **Cross-machine continuity:** At the end of every completed milestone or work session, update [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) with what changed, what was verified, and the exact next agreed step.
5. **Testability first:** Keep server and client logic in real Python packages (`server/api/`, `client/agent/`) covered by `pytest` — never bury large Python programs inside Bash heredocs.
6. **i18n by default:** English (`en`) is the default language across UI, CLI, and `README.md`, with complete Spanish (`es`) translations (`i18n/es.json`, `README.es.md`).
7. **Official OS/DE contracts over fragile hacks:** Prioritize official Linux, Samba/AD, freedesktop, PAM, Polkit, and DE standards; avoid brittle workarounds tied to a specific Plasma or display-manager version.
8. **Always bump SemVer on code changes:** Every code change to `server/` or `client/` MUST bump `PATCH` (`X.Y.Z+1`) in `server/api/__init__.py` (`PACKAGE_VERSION`) and/or `client/agent/__init__.py` (`AGENT_VERSION`) so Cockpit (`client-deploy` / inventory) immediately distinguishes outdated vs updated hosts. Bump `MINOR` (`X.Y+1.0`) for notable features/milestones and `MAJOR` only for breaking changes.

### Working Style (Maintainer Contract)

1. **Short, one thing at a time:** Keep explanations brief and focused on one step or decision at a time — never dump walls of 20–30 items at once.
2. **Blunt technical honesty ("sin anestesia"):** If the maintainer proposes an idea that hurts the architecture, breaks neutrality, adds needless debt, or goes against OS/DE standards, push back directly and clearly without sugarcoating. Keep bad ideas as close to zero as possible.
3. **Park tiny UI polish:** Record minor cosmetic/UI tweaks in the *Small UI Polish* list of [docs/REVIEW-QUEUE.md](docs/REVIEW-QUEUE.md) instead of derailing current work, and alert the maintainer when it reaches ~5 items so they can be batched.

## Key References

- Current progress & next step: [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md)
- Public Extension Contract: [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md)
- Architecture Decision Records: [docs/adr/ADR-001-platform-and-extension-contract.md](docs/adr/ADR-001-platform-and-extension-contract.md)
- Legacy v1.x reference (read-only production repo): `../despliegue-inemmac`
