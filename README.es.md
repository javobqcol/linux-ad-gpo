# linux-ad-gpo

> **Plataforma abierta de nivel empresarial para Samba 4 Active Directory + gestión de GPO en KDE Plasma 6 para flotas Linux multi-distro.**
>
> *English version: [README.md](README.md)*

## Qué ofrece

- **Controlador de Dominio Samba 4 AD** en Debian 13 (Chrony NTP, CA interna/TLS, DC primario + DC secundario HA opcional).
- **Motor GPO real por DN/OU (`linux-ad-gpo-api`):** Evalúa OUs anidadas, grupos y objetos (`Equipo -> Usuario`) directamente contra `sam.ldb` + `SYSVOL`, con caché local offline en clientes y auditoría JSONL.
- **Interfaz web en Cockpit (EN / ES):** Plugins neutros para administrar Active Directory (`ad-directory`) y políticas de KDE Plasma 6, sistema, navegadores y Flatpak (`plasma-gpo`).
- **Orquestador cliente multi-distro:** Compatible con Arch Linux, Fedora KDE, Debian/Kubuntu KDE y openSUSE Leap/Tumbleweed KDE con capas Kiosk reversibles y no destructivas.
- **Plataforma abierta y extensible ([Contrato de Extensiones v1](docs/CONTRACT-V1.md)):** Extensible mediante `extensions.d/`, tokens con alcance (`tokens.d/`), `/api/v1/*` y hooks cliente `*.d/` (primera extensión oficial: `labwatch`).

## Estado actual

En desarrollo activo v2.0 — consulta [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) para ver el hito en curso y [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) para la especificación del contrato.

## Licencia

GNU General Public License v3.0 o posterior ([LICENSE](LICENSE)).
