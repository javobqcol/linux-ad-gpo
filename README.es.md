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
3. [Capacidades núcleo y diseño técnico](#capacidades-núcleo-y-diseño-técnico)
4. [Red, DNS y descubrimiento de servicios](#red-dns-y-descubrimiento-de-servicios)
5. [Plataforma abierta de extensiones (`Contract v1`)](#plataforma-abierta-de-extensiones-contract-v1)
6. [Referencia técnica (puertos, rutas y systemd)](#referencia-técnica-puertos-rutas-y-systemd)
7. [Soporte de clientes multi-distro](#soporte-de-clientes-multi-distro)
8. [Guía rápida: crear tu primera GPO en Cockpit](#guía-rápida-crear-tu-primera-gpo-en-cockpit)
9. [Pruebas en máquinas virtuales (KVM · VirtualBox · VMware)](#pruebas-en-máquinas-virtuales-kvm--virtualbox--vmware)
10. [Hoja de ruta, pruebas y estado](#hoja-de-ruta-pruebas-y-estado)
11. [Licencia](#licencia)

---

## ¿Por qué existe `linux-ad-gpo`?

Linux cuenta con servidores de directorio maduros (Samba 4 AD, FreeIPA), pero las organizaciones que despliegan escritorios Linux siguen sin contar con un equivalente abierto, ligero y llave en mano de **Active Directory + Consola de Directivas de Grupo (GPMC)** para estaciones KDE Plasma 6 en múltiples distribuciones.

**`linux-ad-gpo`** cubre esa capa sin dependencias propietarias ni suposiciones de negocio:

- **100 % agnóstica:** Sirve para empresas, oficinas, universidades, bibliotecas, entidades públicas y colegios, sin OUs ni roles quemados en el código.
- **Herencia real de AD:** Evalúa Distinguished Names reales en Active Directory (`sam.ldb`) y políticas replicables en **SYSVOL** a través de OUs anidadas, grupos y equipos/usuarios.
- **Plataforma abierta y extensible:** Publica un [Contrato de Extensiones v1](docs/CONTRACT-V1.md) versionado para que productos especializados (como [`labwatch`](../labwatch) para control de aula, soporte remoto, CMDB, cuotas de impresión o SIEM) se acoplen sin modificar una sola línea del núcleo.

---

## Arquitectura

```mermaid
flowchart TB
    subgraph CORE["Plataforma Core linux-ad-gpo (Debian 13 — 100% Neutra)"]
        direction TB
        AD["Samba 4 AD DC (dc01 + dc02 HA opcional)<br/>LDAP · Kerberos · DNS Interno :53 · SYSVOL · Chrony NTP"]
        API["linux-ad-gpo-api (HTTPS :8760)<br/>Motor GPO por DN/OU · Inventario · Wallpapers · Directorio · Extensiones"]
        SEC["Capa de Seguridad y Auditoría<br/>CA interna (pki/ca.pem) · Tokens con alcance (tokens.d/) · Auditoría JSONL"]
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
        AGENT["linux-ad-gpo-agent (PAM + timer + worker Flatpak asíncrono)<br/>Hooks *.d/: xdg-layers.d · firefox-policies.d · guards · polkit · inventory.d"]
        EXTAG["Agentes de Extensión opcionales<br/>Composición limpia vía *.d/ sin colisiones de archivos"]
    end

    EXT1 -- "HTTPS + token extension:read" --> API
    EXTN -. "Contrato v1" .-> API
    SSSD <--> AD
    AGENT -- "HTTPS + token agent" --> API
    EXTAG -. "Hooks cliente *.d/" .-> AGENT
```

---

## Capacidades núcleo y diseño técnico

### 1. Motor de evaluación GPO nativo de AD (`server/api/gpo_engine.py`)
- Consulta los DNs reales de equipos (`sAMAccountName=<HOST>$`) y usuarios (`sAMAccountName=<USER>`) directamente en `sam.ldb` (con caché TTL de 30 s y expansión recursiva de `memberOf` protegida contra ciclos).
- Precedencia determinista estricta (las reglas posteriores prevalecen):
  1. **Ámbito de Equipo (`scope: "machine"`):** `OU raíz → … → OU hoja → Grupo de equipo → Equipo`
  2. **Ámbito de Usuario (`scope: "user"`):** `OU raíz → … → OU hoja → Grupo de usuario → Usuario`
- **Dominios de políticas declarativas:**
  - **KDE Plasma 6 Kiosk y UX:** capas XDG por usuario reversibles y no destructivas (`kdeglobals` con `[$i]` por clave, `kscreenlockerrc`, ocultado de `.desktop`, reconstrucción automática de `ksycoca6`, fondos de SDDM / escritorio / pantalla de bloqueo).
  - **Navegadores gestionados:** políticas corporativas para Google Chrome, Chromium, **Brave**, **Microsoft Edge** y Mozilla Firefox / ESR / LibreWolf (listas negras/blancas de URLs, incógnito, DevTools, extensiones, DoH, SafeSearch, página de inicio y marcadores gestionados).
  - **Sistema, cuarentena y energía:** umbrales `faillock`, bloqueo de suspensión (`systemd` + PowerDevil), desactivación de Bluetooth, control USB vía Polkit por usuario, apagado diario programado y **cuarentena real de equipos** (inactivar un equipo en Cockpit cierra sesiones de dominio activas y borra la caché offline de SSSD).
  - **Recursos compartidos:** montaje automático SMB (Kerberos SSO con respaldo de ticket de máquina) y NFS (`ro`/`rw`) con herencia y sobreescritura.
  - **Scripts de inicio de sesión (`logon_scripts`):** 3 estados por script (`enabled` / `disabled` / `unset`) + interruptor maestro, ejecutados de forma asíncrona bajo `nice -n 19 ionice -c 3`.
  - **Despliegue declarativo de software Flatpak (`scope: "machine"`):** equivalente multi-distro a despliegue MSI (`install` / `absent` / `unset` + mirror HTTP local opcional), aplicado por un worker systemd de prioridad mínima solo cuando cambia `rules_hash`.
- **Resiliencia y HA:** `rules_hash` determinista (`sha256:...`), caché GPO offline en clientes (`/var/cache/linux-ad-gpo/`) y failover multi-DC (`DC_SERVERS` para `dc01`/`dc02`).

### 2. Modelo de seguridad empresarial
- **PKI interna y HTTPS (`:8760`):** CA del dominio automática (`/etc/linux-ad-gpo/pki/ca.pem`) sirviendo TLS 1.2+ por defecto y reutilizable por extensiones.
- **Tokens con alcance (`/etc/linux-ad-gpo/tokens.d/`):** almacenados exclusivamente como hash SHA-256 y validados en tiempo constante (`hmac.compare_digest`), aislando roles `agent`, `extension:read` y `admin` (`401`/`403`).
- **Auditoría estructurada (`/var/log/linux-ad-gpo/audit.jsonl`):** bitácora JSONL thread-safe de fallos de autenticación, reportes de inventario y acciones administrativas.
- **i18n y autodetección regional:** inglés (`en`) por defecto + español (`es`) completo en UI, CLI y documentación; hereda `LOCALE`, `TIMEZONE` y `KEYMAP` del entorno del servidor.

---

## Red, DNS y descubrimiento de servicios

`linux-ad-gpo` se integra de forma limpia en cualquier infraestructura de red existente (MikroTik, pfSense, Cisco, Ubiquiti, libvirt o LAN dedicada):

1. **DNS interno autoritativo de AD (Samba 4):** El controlador de dominio atiende DNS (`:53`) para el dominio AD (ej. `ad.example.internal`), reenvía consultas externas (ej. `1.1.1.1` / `8.8.8.8`) y crea automáticamente la zona DNS inversa.
2. **Registro DNS automático de estaciones (Kerberos GSS-TSIG):** Los clientes usan SSSD con `dyndns_update = True`, `dyndns_update_ptr = True` y `ad_server` / `krb5_server` explícitos (evitando problemas RFC 3597 de `c-ares 1.34+`). Cada estación actualiza sus propios registros `A` y `PTR` directo en Samba AD usando su keytab de máquina (`HOST$@REALM`), sin depender de qué router entregue el DHCP.
3. **Impresoras de red y dispositivos fuera del dominio (Avahi / mDNS):** `avahi-daemon` y `nss-mdns` (`*.local`) permanecen activos en toda la flota —y se prohíbe usar `.local` como dominio AD— para que impresoras y equipos con IP dinámica funcionen por nombre en la LAN.
4. **Inventario central de MACs:** Los agentes reportan su dirección MAC Ethernet directamente vía `POST /api/v1/inventory` (persistida para Wake-on-LAN y extensiones CMDB).
5. **Kea DHCPv4 + DDNS opcional:** Disponible como módulo opt-in para redes aisladas o topologías multi-VLAN donde el propio servidor deba actuar como servidor DHCP.

---

## Plataforma abierta de extensiones (`Contract v1`)

`linux-ad-gpo` nunca referencia productos externos en su código. Toda extensión se integra mediante [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md):

| Capa | Interfaz de extensión | Comportamiento |
|---|---|---|
| **Descubrimiento servidor** | `/etc/linux-ad-gpo/server.conf` + `/etc/linux-ad-gpo/pki/ca.pem` | Lectura de dominio, DC, API y CA del dominio |
| **Registro servidor** | `/etc/linux-ad-gpo/extensions.d/<ext>.json` + `GET /api/v1/extensions` | Metadatos de extensión, health check y enlace UI |
| **API REST Core** | `GET /api/v1/{directory/{ous,computers,groups},inventory,extensions}` | Acceso `extension:read` a OUs, equipos, grupos y MACs |
| **Capas XDG cliente** | `/etc/linux-ad-gpo/xdg-layers.d/*.conf` | Overlays KDE Plasma 6 por prioridad (`20-ext` sobre `50-core`, sin mutar `$HOME/.config/kdeglobals`) |
| **Navegadores cliente** | Chrome `managed/*.json` + `/run/linux-ad-gpo/firefox-policies.d/*.json` | Fusión atómica sin pisar políticas del núcleo |
| **Guardias de ejecución** | `/run/linux-ad-gpo/guards/$USER/<app>.<owner>` | Wrappers reversibles no destructivos (`*.core`, `*.<ext>`) |
| **Polkit cliente** | `/etc/polkit-1/rules.d/20-<ext>-*.rules` antes de `49-linux-ad-gpo-*` | Delegación limpia para USB y dispositivos |
| **Inventario cliente** | `/run/linux-ad-gpo/inventory.d/<ext>.json` | Telemetría de extensiones agregada bajo `extensions{}` |

- **Extensión oficial #1:** [`labwatch`](../labwatch) — suite multi-sala de control de aula, modos evaluación/atención y Portal Web Docente HTTPS independiente (`:8443`).

---

## Referencia técnica (puertos, rutas y systemd)

| Componente | Puertos / Rutas / Unidades |
|---|---|
| **Samba 4 AD DC** | DNS `53/tcp+udp`, Kerberos `88`, NTP `123/udp`, LDAP `389`, SMB `445`, LDAPS `636`, RPC `135` · `samba-ad-dc.service`, `chrony.service` |
| **API REST Core** | HTTPS `8760/tcp` · `/opt/linux-ad-gpo/api/`, `/etc/linux-ad-gpo/server.conf`, `/etc/linux-ad-gpo/tokens.d/` · `linux-ad-gpo-api.service` |
| **Cockpit Admin UI** | HTTPS `9090/tcp` · `/usr/share/cockpit/{ad-directory,plasma-gpo}/` · `cockpit.socket` |
| **Almacén y datos** | `/var/lib/samba/sysvol/<DOMAIN>/linux-gpo/`, `/var/lib/linux-ad-gpo/inventory/`, `/srv/samba/wallpapers/`, `/var/log/linux-ad-gpo/audit.jsonl` |
| **Agente cliente** | `/etc/linux-ad-gpo/`, `/usr/local/lib/linux-ad-gpo/`, `/run/linux-ad-gpo/`, `/var/cache/linux-ad-gpo/` · `linux-ad-gpo-sync.{service,timer}`, `linux-ad-gpo-flatpak.service`, `linux-ad-gpo-wol.service` |

---

## Soporte de clientes multi-distro

Orquestador modular único (`client/deploy.sh`) + agente Python con pruebas unitarias (`client/agent/`) + tema SDDM Qt6 corporativo (3 presets: `dark`, `light`, `split` con iconos SVG de dominio/red/batería) validado en vivo en las 4 familias KDE Plasma 6:

- **Arch Linux / EndeavourOS** (`pacman`)
- **Fedora KDE** (`dnf` + SELinux `restorecon` + `authselect`)
- **Debian 13 KDE / Kubuntu** (`apt` + `pam-auth-update` + `update-ca-certificates`)
- **openSUSE Leap 16.1 / Tumbleweed KDE** (`zypper` + `pam-config` + `/usr/lib/pam.d/sddm` stateless)

```bash
cp client/client.conf.example client/client.conf
# Edita DOMAIN, REALM, SERVER_IP y SSH_USER

./client/deploy.sh --fetch-creds
./client/deploy.sh --host WKST-01,WKST-02 --tasks ad-join,base,agent --ssh-user sysadmin
```

> **¿Ya tienes un Samba 4 AD DC en producción?** `server/install.sh` detecta automáticamente `/var/lib/samba/private/sam.ldb`, omite el provisionamiento, conserva intactos tus usuarios/grupos/OUs/equipos y arranca sin políticas impuestas hasta que enlaces GPOs desde Cockpit.

---

## Guía rápida: crear tu primera GPO en Cockpit

Una instalación limpia arranca sin políticas precargadas (salvo que decidas cargar datos de ejemplo con `./server/scripts/load-demo-data.sh`). Crear y enlazar tu primera GPO toma menos de 2 minutos:

1. **Entra a Cockpit** en `https://<IP-SERVIDOR>:9090` y haz clic en **Acceso limitado → Activar acceso administrativo** arriba a la derecha (tanto `AD Directory` como `Linux GPO Policies` heredan el idioma de Cockpit automáticamente y se recargan solos al activar permisos administrativos).
2. **Organiza tu directorio en `AD Directory`:**
   - En **OUs**, crea tu estructura organizativa (ej. `OU=Piso1` dentro de `OU=Workstations`, o `OU=Operaciones` dentro de `OU=Users`).
   - En **Grupos** / **Usuarios** (o **Importar en lote** desde CSV/Excel), crea tus cuentas y asigna grupos o estaciones permitidas.
   - En **Equipos**, mueve las estaciones unidas al dominio a su OU correspondiente.
3. **Crea una directiva en `Linux GPO Policies`:**
   - Haz clic en **`+ Nuevo GPO`** (o en **`Cargar GPOs base`** si deseas plantillas neutras iniciales).
   - Escribe un nombre (ej. `Energía y Flatpak Estaciones`) y elige el **Ámbito de Directiva**:
     - **Configuración de Equipo:** energía/suspensión, `faillock`, fondo de SDDM, apagado programado y despliegue declarativo de **apps Flatpak** (`install` / `absent` / `unset`).
     - **Configuración de Usuario:** Kiosk/KCM de KDE Plasma 6, políticas de Chrome/Chromium/Firefox, fondo de escritorio, carpetas SMB/NFS, bloqueo USB por Polkit y scripts de inicio en 3 estados.
   - Marca solo las reglas que quieras aplicar (`Enabled` / `Disabled`); deja el resto en `Unset` para respetar la herencia de GPOs superiores.
   - Haz clic en **`Guardar GPO`**.
4. **Enlaza la GPO en `Vínculos Activos`:**
   - Elige el **Nivel** (`OU`, `Grupo de AD`, `Equipo específico` o `Usuario específico`), selecciona el destino, escoge tu GPO y pulsa **`Vincular`**.
   - **Consejo de precedencia:** Primero se aplican las GPO de Equipo (`OU Raíz → OU Hoja → Grupo → Equipo`) y luego las de Usuario (`OU Raíz → OU Hoja → Grupo → Usuario`). Por ejemplo, enlaza una GPO restrictiva a `OU=Users` y una GPO sin restricciones al grupo `IT-Admins`.

> *Las capturas reales (`docs/images/cockpit-ad-directory.png`, `docs/images/cockpit-plasma-gpo.png`) se pueden añadir directamente en `docs/images/`.*

---

## Pruebas en máquinas virtuales (KVM · VirtualBox · VMware)

Cualquier persona puede evaluar la plataforma completa en un solo equipo (**8–16 GB de RAM**) sin alterar su red real.

### Topología recomendada de laboratorio

```text
         [ Router virtual / NAT + DHCP (10.10.0.0/24) ]
         Gateway: 10.10.0.1 (KVM/VBox) o 10.10.0.2 (VMware)
         Rango DHCP: 10.10.0.50 – 10.10.0.200
                          │
        ┌─────────────────┼─────────────────┐
        │ 1 NIC (fija)    │ 1 NIC (DHCP)    │ 1 NIC (DHCP)
   ┌────┴─────────┐ ┌─────┴───────┐   ┌─────┴───────┐
   │    dc01      │ │   wkst-01   │   │   wkst-02   │
   │  Debian 13   │ │ KDE Plasma 6│   │ KDE Plasma 6│
   │  10.10.0.10  │ │ (Arch/Fed.) │   │ (Deb/openS.)│
   └──────────────┘ └─────────────┘   └─────────────┘
```

| VM | Sistema Operativo | vCPU | RAM | Disco | Red |
|---|---|---|---|---|---|
| **`dc01`** | Debian 13 (Trixie), sin escritorio | 2 | 2 GB | 25 GB | 1 NIC — IP fija `10.10.0.10/24` |
| **`wkst-01`** | Arch / Fedora / Debian / openSUSE KDE Plasma 6 | 2 | 3 GB | 25 GB | 1 NIC — DHCP en la misma red virtual |

> **Regla de oro:** Toma siempre un **snapshot `clean-base`** justo después de instalar el SO base (antes de instalar Samba AD o unir el cliente al dominio) para revertir pruebas en segundos.

### Opción 1: KVM / QEMU (`libvirt` + `virt-manager`) — Automatizado (~2 min)

Incluye scripts listos para usar (compatibles con Btrfs `+C` NoCOW y snapshots internos compactos en `qcow2`):

```bash
# 1. Crear red NAT+DHCP 'gpo-v2-net' (10.10.0.1/24, DNS=10.10.0.10) + DC Debian 13 cloud-init (10.10.0.10)
sudo ./tools/vm-lab/lab-dc01.sh up

# 2. Esperar a que termine cloud-init y guardar snapshot limpio (revierte en segundos con 'reset')
ssh -o StrictHostKeyChecking=accept-new admin@10.10.0.10 "cloud-init status --wait || true"
sudo ./tools/vm-lab/lab-dc01.sh snapshot

# 3. Crear cualquier cliente KDE Plasma 6 conectado a 'gpo-v2-net'
sudo ./tools/vm-lab/lab-client.sh create v2-wkst01 /ruta/al/iso-kde.iso
```

- Acceso directo desde el anfitrión: `ssh admin@10.10.0.10`, Cockpit `https://10.10.0.10:9090`, API GPO `https://10.10.0.10:8760`.

### Opción 2: VirtualBox (Linux / Windows / macOS)

1. Abre **Archivo → Herramientas → Administrador de red → Redes NAT → Crear**:
   - Nombre: `gpo-v2-net`, Prefijo IPv4: `10.10.0.0/24`, **Habilitar DHCP** marcado.
   - Añade reglas de **Reenvío de puertos** para llegar a `dc01` desde tu equipo anfitrión:
     - `SSH`: Anfitrión `127.0.0.1:2222` → Invitado `10.10.0.10:22`
     - `Cockpit`: Anfitrión `127.0.0.1:9090` → Invitado `10.10.0.10:9090`
     - `LabWatch` *(opcional)*: Anfitrión `127.0.0.1:8443` → Invitado `10.10.0.10:8443`
   *(Alternativa: añadir una segunda tarjeta **Solo-anfitrión (Host-Only)** en `dc01` para entrar directo por IP sin reenvío de puertos.)*
2. Conecta el **Adaptador 1** de `dc01` y de todos los clientes KDE a **Red NAT → `gpo-v2-net`**.
3. Configura `dc01` con IP fija `10.10.0.10/24`, puerta de enlace `10.10.0.1` y DNS `1.1.1.1` (el instalador del servidor cambia DNS a Samba AD automáticamente).
4. En los clientes KDE, habilita `sshd` y toma snapshot. Al unir al dominio, `client/deploy.sh` apunta el DNS de NetworkManager directo a `10.10.0.10`.

### Opción 3: VMware Workstation / Player / Fusion

1. Abre **Virtual Network Editor** (como administrador):
   - Selecciona **VMnet8 (NAT)** (o crea una red NAT dedicada ej. `VMnet2`), define la subred `10.10.0.0 / 255.255.255.0`, deja activo **Use local DHCP service** (ej. rango `10.10.0.50 – 10.10.0.200`) y anota la IP de la puerta de enlace NAT (VMware usa **`10.10.0.2`** por defecto).
2. Conecta el **Adaptador de red 1** de `dc01` y de todos los clientes KDE a ese mismo `VMnet`.
3. Configura `dc01` con IP fija `10.10.0.10/24`, puerta de enlace `10.10.0.2` y DNS `1.1.1.1`.
4. Como VMware crea una interfaz virtual del anfitrión en esa red NAT, accedes directo desde tu PC a `ssh admin@10.10.0.10` y `https://10.10.0.10:9090`.
5. En los clientes KDE, activa `sshd` y guarda snapshot; `client/deploy.sh` apunta el DNS a `10.10.0.10` al unirlos al dominio.

> **Prueba en topología aislada con servidor como gateway:** En cualquiera de los 3 hipervisores también puedes asignar 2 tarjetas a `dc01` (WAN NAT + Red interna aislada / VMware LAN Segment sin DHCP del hipervisor) y activar el módulo opcional **Kea DHCPv4** + NAT en `dc01`.

---

## Hoja de ruta, pruebas y estado

- [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) — Progreso vivo por hitos y continuidad multi-equipo
- [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) — Especificación normativa del Contrato de Extensiones v1
- [docs/adr/ADR-001-platform-and-extension-contract.md](docs/adr/ADR-001-platform-and-extension-contract.md) — Registro de decisiones arquitectónicas

```bash
# Ejecutar pruebas unitarias y de integración HTTP (cero dependencias externas)
python3 -m unittest discover -s tests -v
```

---

## Licencia

GNU General Public License v3.0 o posterior ([LICENSE](LICENSE)).
