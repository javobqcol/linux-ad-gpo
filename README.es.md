# linux-ad-gpo

[![Licencia: GPL v3](https://img.shields.io/badge/Licencia-GPLv3-blue.svg)](LICENSE)
[![Servidor: Debian 13](https://img.shields.io/badge/Servidor-Debian%2013%20Trixie-A81D33.svg)](#arquitectura)
[![Clientes: Multi-Distro Plasma 6](https://img.shields.io/badge/Clientes-Arch%20%7C%20Fedora%20%7C%20Debian%20%7C%20openSUSE-1793D1.svg)](#soporte-de-clientes-multi-distro)
[![Contrato: Extensiones v1](https://img.shields.io/badge/Contrato%20Extensiones-v1.0-2ea44f.svg)](docs/CONTRACT-V1.md)

> **Plataforma abierta de nivel empresarial para Samba 4 Active Directory + gestión de Directivas de Grupo (GPO) en KDE Plasma 6 para flotas Linux multi-distro — 100 % neutra, autohospedada y extensible por contrato.**
>
> *English version: [README.md](README.md)*

---

## Tabla de contenidos

1. [¿Por qué existe `linux-ad-gpo`?](#por-qué-existe-linux-ad-gpo)
2. [Arquitectura](#arquitectura)
3. [Diseño del núcleo y capacidades empresariales](#diseño-del-núcleo-y-capacidades-empresariales)
4. [Diseño de red y DNS (sin `isc-dhcp-server` heredado)](#diseño-de-red-y-dns-sin-isc-dhcp-server-heredado)
5. [Plataforma abierta de extensiones (`Contract v1`)](#plataforma-abierta-de-extensiones-contract-v1)
6. [Soporte de clientes multi-distro](#soporte-de-clientes-multi-distro)
7. [Laboratorio rápido en VMs (KVM / QEMU)](#laboratorio-rápido-en-vms-kvm--qemu)
8. [Hoja de ruta y estado del proyecto](#hoja-de-ruta-y-estado-del-proyecto)
9. [Licencia](#licencia)

---

## ¿Por qué existe `linux-ad-gpo`?

Linux cuenta con servidores de directorio maduros (Samba 4 AD, FreeIPA), pero las organizaciones que despliegan escritorios Linux siguen sin contar con un equivalente abierto, ligero y llave en mano de **Active Directory + Consola de Directivas de Grupo (GPMC)** para estaciones KDE Plasma 6 en múltiples distribuciones.

**`linux-ad-gpo`** resuelve ese vacío sin ataduras propietarias ni acoplamientos específicos:

- Sirve igual para **empresas, oficinas, universidades, bibliotecas, entidades públicas y colegios**, sin Unidades Organizativas (OUs) ni roles quemados en el código.
- Evalúa **Distinguished Names reales en Active Directory (`sam.ldb`)** y políticas replicables en **SYSVOL** con herencia real de OUs anidadas, grupos y equipos/usuarios.
- Nace como una **plataforma abierta** con un [Contrato de Extensiones v1](docs/CONTRACT-V1.md) público y versionado, para que productos especializados (como [`labwatch`](../labwatch) para control de aula, soporte remoto, inventario CMDB o SIEM) se acoplen sin modificar una línea del núcleo.

---

## Arquitectura

```mermaid
flowchart TB
    subgraph CORE["Plataforma Core linux-ad-gpo (Debian 13 — 100% Neutra)"]
        direction TB
        AD["Samba 4 AD DC (dc01 + dc02 HA opcional)<br/>LDAP · Kerberos · DNS :53 · SYSVOL · Chrony NTP"]
        API["linux-ad-gpo-api (HTTPS :8760)<br/>Motor GPO por DN/OU · Inventario · Wallpapers · Directorio · Extensiones"]
        SEC["Capa de Seguridad Empresarial<br/>CA interna (pki/ca.pem) · Tokens con alcance (tokens.d/) · Auditoría JSONL"]
        UI["Cockpit Web (:9090, i18n EN/ES)<br/>ad-directory · plasma-gpo"]
        AD <--> API
        SEC --> API
        AD <--> UI
        API <--> UI
    end

    subgraph EXTS["Ecosistema de Extensiones (Contrato v1)"]
        direction TB
        EXT1["Extensión #1: labwatch<br/>Suite Multi-Sala de Aula + Portal Docente HTTPS (:8443)"]
        EXTN["Futuras Extensiones (#2, #3...)<br/>Soporte Remoto · CMDB/Activos · Cuota Impresión · Cartelería · SIEM"]
    end

    subgraph CLIENTS["Estaciones Linux Multi-Distro (KDE Plasma 6)"]
        direction TB
        SSSD["SSSD (ad_server explícito + dyndns_update=True + Avahi *.local)"]
        AGENT["linux-ad-gpo-agent (PAM + timer + worker Flatpak asíncrono)<br/>Expone hooks *.d/: xdg-layers.d · firefox-policies.d · guards · polkit · inventory.d"]
        EXTAG["Agentes de Extensión opcionales<br/>Composición limpia vía *.d/ sin colisiones de archivos"]
    end

    EXT1 -- "HTTPS + token extension:read" --> API
    EXTN -. "Contrato v1" .-> API
    SSSD <--> AD
    AGENT -- "HTTPS + token agent" --> API
    EXTAG -. "Hooks cliente *.d/" .-> AGENT
```

---

## Diseño del núcleo y capacidades empresariales

### 1. Motor GPO por DN/OU real (`server/api/gpo_engine.py`)
- Consulta los DNs reales de equipos y usuarios directamente en `sam.ldb` (con caché TTL y resolución recursiva de `memberOf` protegida contra ciclos).
- Precedencia estricta y determinista (lo más específico prevalece):
  1. **Ámbito de Equipo (`scope: "machine"`):** `OU raíz → … → OU hoja → Grupo de equipo → Equipo`
  2. **Ámbito de Usuario (`scope: "user"`):** `OU raíz → … → OU hoja → Grupo de usuario → Usuario`
- **Dominios de políticas declarativas:**
  - **KDE Plasma 6 Kiosk y UX:** capas XDG por usuario reversibles y no destructivas (`kdeglobals`, `kscreenlockerrc`, ocultado de `.desktop`, reconstrucción automática de `ksycoca6`, fondos de SDDM / escritorio / pantalla de bloqueo).
  - **Navegadores:** políticas gestionadas para Google Chrome, Chromium y Mozilla Firefox / ESR (listas negras/blancas de URLs, incógnito, DevTools, extensiones, DoH, SafeSearch, página de inicio y marcadores).
  - **Sistema y energía:** política `faillock`, bloqueo de suspensión/hibernación (`systemd` + PowerDevil), desactivación de Bluetooth, control USB vía Polkit y apagado diario programado.
  - **Recursos compartidos:** montaje automático SMB (Kerberos SSO) y NFS (`ro`/`rw`) con herencia y sobreescritura.
  - **Scripts de inicio de sesión (`logon_scripts`):** 3 estados por script (`enabled` / `disabled` / `unset`) + interruptor maestro, ejecutados bajo `nice -n 19 ionice -c 3`.
  - **Despliegue declarativo de Flatpak (`scope: "machine"`):** equivalente Linux a instalación de software MSI (`install` / `absent` / `unset` + mirror HTTP local opcional), aplicado de forma asíncrona por un worker systemd de prioridad mínima solo cuando cambia `rules_hash`.
- **Resiliencia:** caché GPO local offline en clientes (`/var/cache/linux-ad-gpo/`) y failover multi-DC (`DC_SERVERS`).

### 2. Seguridad empresarial por defecto
- **CA interna y HTTPS (`:8760`):** generación automática de CA del dominio (`/etc/linux-ad-gpo/pki/ca.pem`) sirviendo TLS 1.2+ por defecto y reutilizable por extensiones.
- **Tokens con alcance (`/etc/linux-ad-gpo/tokens.d/`):** almacenados solo como hash SHA-256 y validados en tiempo constante (`hmac.compare_digest`), separando roles `agent`, `extension:read` y `admin`.
- **Auditoría estructurada (`/var/log/linux-ad-gpo/audit.jsonl`):** registro JSONL de fallos de autenticación, reportes de inventario y acciones administrativas.
- **i18n y autodetección regional:** inglés (`en`) por defecto + español (`es`) completo en UI, CLI y documentación; hereda `LOCALE`, `TIMEZONE` y `KEYMAP` del entorno del servidor.

---

## Diseño de red y DNS (sin `isc-dhcp-server` heredado)

`linux-ad-gpo` retira el obsoleto `isc-dhcp-server` (sin soporte desde 2022) y convive de forma nativa con **cualquier router empresarial existente** (MikroTik, pfSense, Cisco, Ubiquiti, libvirt, etc.):

1. **Estaciones de dominio (Linux/Windows):** cada equipo actualiza sus propios registros DNS `A` y `PTR` directamente en Samba AD mediante **SSSD `dyndns_update = True`** (Kerberos GSS-TSIG con la cuenta de máquina `EQUIPO$@REALM`), sin depender del servidor DHCP.
2. **Impresoras de red y dispositivos fuera del dominio:** **Avahi / mDNS (`*.local`)** permanece activo en toda la flota (y se prohíbe usar `.local` como dominio AD) para que impresoras y equipos con IP dinámica funcionen por nombre sin configuración extra en la LAN.
3. **Inventario de MACs:** los agentes reportan directamente su MAC Ethernet a `/api/v1/inventory` (eliminando la necesidad de leer `dhcpd.leases` para Wake-on-LAN o CMDB).
4. **Kea DHCPv4 + DDNS opcional:** módulo opt-in para redes aisladas o escenarios multi-VLAN donde el propio servidor deba entregar DHCP.

---

## Plataforma abierta de extensiones (`Contract v1`)

`linux-ad-gpo` nunca referencia extensiones concretas en su código. Toda extensión se integra exclusivamente mediante [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md):

| Capa | Interfaz de extensión | Propósito |
|---|---|---|
| **Descubrimiento servidor** | `/etc/linux-ad-gpo/server.conf` + `/etc/linux-ad-gpo/pki/ca.pem` | Lectura de dominio, DC, API y CA del dominio |
| **Registro servidor** | `/etc/linux-ad-gpo/extensions.d/<ext>.json` + `GET /api/v1/extensions` | Registro de metadatos, salud y enlaces de UI |
| **API Core** | `GET /api/v1/{directory/{ous,computers,groups},inventory,extensions}` | Acceso `extension:read` a topología AD y MACs |
| **Capas XDG cliente** | `/etc/linux-ad-gpo/xdg-layers.d/*.conf` | Overlays KDE Plasma 6 por prioridad (ej. `20-ext` sobre `50-core`) |
| **Navegadores cliente** | Chrome `managed/*.json` + `/run/linux-ad-gpo/firefox-policies.d/*.json` | Composición atómica sin pisar políticas del núcleo |
| **Guardias de ejecución** | `/run/linux-ad-gpo/guards/$USER/<app>.<owner>` | Bloqueo reversible no destructivo de apps (`*.core`, `*.<ext>`) |
| **Polkit cliente** | `/etc/polkit-1/rules.d/20-<ext>-*.rules` antes de `49-linux-ad-gpo-*` | Delegación limpia para USB y dispositivos |
| **Inventario cliente** | `/run/linux-ad-gpo/inventory.d/<ext>.json` | Telemetría de extensiones agregada al inventario central |

- **Extensión oficial #1:** [`labwatch`](../labwatch) — suite multi-sala de control de aula, modo evaluación/atención y Portal Web Docente HTTPS independiente (`:8443`).

---

## Soporte de clientes multi-distro

Orquestador único (`client/deploy.sh`) + agente Python modular (`client/agent/`) compatible con KDE Plasma 6 en:

- **Arch Linux / EndeavourOS** (`pacman`)
- **Fedora KDE** (`dnf` + SELinux `restorecon` + `authselect`)
- **Debian 13 KDE / Kubuntu** (`apt` + `pam-auth-update`)
- **openSUSE Leap 16.1 / Tumbleweed KDE** (`zypper` + `pam-config` + `/usr/lib/pam.d/sddm` stateless)

---

## Laboratorio rápido en VMs (KVM / QEMU)

Levanta en ~2 minutos un servidor Debian 13 limpio (`10.10.0.10`) detrás de un router virtual NAT+DHCP (`10.10.0.1`), listo para snapshots rápidos y compatible con Btrfs `+C` (NoCOW):

```bash
# 1. Crear red router NAT+DHCP (gpo-v2-net) y servidor Debian 13 (10.10.0.10)
sudo ./tools/vm-lab/lab-dc01.sh up

# 2. Guardar snapshot limpio (revierte en 3 s en cualquier momento con 'reset')
sudo ./tools/vm-lab/lab-dc01.sh snapshot

# 3. Crear cualquier cliente KDE Plasma 6 conectado a gpo-v2-net
sudo ./tools/vm-lab/lab-client.sh create v2-wkst01 /ruta/a/distro-kde.iso
```

---

## Hoja de ruta y estado del proyecto

Consulta el avance por hito, las decisiones de arquitectura y la continuidad multi-equipo en:

- [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) — Estado vivo de hitos y comandos de verificación
- [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) — Especificación normativa del Contrato de Extensiones v1
- [docs/adr/ADR-001-platform-and-extension-contract.md](docs/adr/ADR-001-platform-and-extension-contract.md) — Registro de decisiones arquitectónicas

```bash
# Ejecutar pruebas unitarias y de integración HTTP (cero dependencias externas)
python3 -m unittest discover -s tests -v
```

---

## Licencia

GNU General Public License v3.0 o posterior ([LICENSE](LICENSE)).
