# linux-ad-gpo

[![Licencia: GPL v3](https://img.shields.io/badge/Licencia-GPLv3-blue.svg)](LICENSE)
[![Versión: v2.2.0](https://img.shields.io/badge/Versi%C3%B3n-v2.2.0-0066CC.svg)](#alcance-honesto-y-hoja-de-ruta-v22)
[![Servidor: Debian 13](https://img.shields.io/badge/Servidor-Debian%2013%20Trixie-A81D33.svg)](#arquitectura)
[![Clientes: Multi-Distro KDE y GNOME](https://img.shields.io/badge/Clientes-Arch%20%7C%20Fedora%20%7C%20Debian%20%7C%20openSUSE-1793D1.svg)](#matriz-de-soporte-kde-plasma-6-y-gnome)
[![Contrato: Extension v1](https://img.shields.io/badge/Contrato%20Extensiones-v1.0-2ea44f.svg)](docs/CONTRACT-V1.md)

> **Plataforma open-source de Samba 4 Active Directory + Políticas de Grupo (GPO) para flotas de escritorio Linux (KDE Plasma 6 y GNOME) multi-distribución — 100 % neutral, autoalojada y extensible por contrato.**
>
> *English version: [README.md](README.md)*

---

## Contenido

1. [Por qué existe `linux-ad-gpo`](#por-qué-existe-linux-ad-gpo)
2. [Arquitectura](#arquitectura)
3. [Qué incluye `v2.2.0`](#qué-incluye-v220)
4. [Inicio rápido (3 comandos)](#inicio-rápido-3-comandos)
5. [Matriz de soporte (KDE Plasma 6 y GNOME)](#matriz-de-soporte-kde-plasma-6-y-gnome)
6. [Red, DNS y descubrimiento en LAN](#red-dns-y-descubrimiento-en-lan)
7. [Plataforma abierta de extensiones (`Contract v1`)](#plataforma-abierta-de-extensiones-contract-v1)
8. [Herramientas CLI, puertos, rutas y systemd](#herramientas-cli-puertos-rutas-y-systemd)
9. [Pruebas en máquinas virtuales (KVM · VirtualBox · VMware)](#pruebas-en-máquinas-virtuales-kvm--virtualbox--vmware)
10. [Alcance honesto y hoja de ruta v2.2](#alcance-honesto-y-hoja-de-ruta-v22)
11. [Pruebas y licencia](#pruebas-y-licencia)

---

## Por qué existe `linux-ad-gpo`

Linux cuenta con directorios maduros (Samba 4 AD, FreeIPA), pero las organizaciones con escritorios Linux siguen sin tener un equivalente limpio, ligero y abierto a **Active Directory + Administración de Políticas de Grupo (GPMC)** que funcione de forma coherente en varias distribuciones.

**`linux-ad-gpo`** cubre ese hueco sin ataduras comerciales ni supuestos de un solo sector:

- **100 % neutral:** sirve en empresas, oficinas, universidades, bibliotecas, entidades públicas o colegios sin OUs ni roles cableados.
- **Herencia real de AD:** evalúa los Distinguished Names reales de Active Directory (`sam.ldb`) y las políticas en **SYSVOL** por OUs anidadas, grupos recursivos y equipos/usuarios específicos.
- **Cero tatuaje (*zero tattooing*):** todas las políticas se aplican con drop-ins reversibles del SO/DE (`xdg-layers.d/`, `dconf/db/gpo.d/`, `sudoers.d/`, colas CUPS gestionadas, `mount --bind`, AccountsService). Al desvincular o desactivar una GPO, la estación vuelve limpiamente a su estado original.
- **Extensible por contrato:** expone el [Contrato de Extensiones v1](docs/CONTRACT-V1.md) para que herramientas especializadas (como [`aulawatch`](https://github.com/javobqcol/aulawatch) para control de aulas, soporte remoto, CMDB o SIEM) se integren sin tocar el núcleo.

---

## Capturas de pantalla

![Despliegue de Clientes Multi-Distribución en Cockpit](docs/screenshots/client-deploy.png)
*Cockpit `client-deploy`: flota real multi-distribución (Arch Linux, Fedora 45, Debian 13, openSUSE Tumbleweed y GNOME), llave SSH del DC y hook Contract v1 para extensiones.*

![Asistente GPO en Cockpit](docs/screenshots/gpo-wizard.png)
*Cockpit `gpo-wizard`: asistente guiado de 5 pasos con plantillas neutrales y plantillas de extensiones Contract v1.*

<details>
<summary><strong>Ver consola completa de Políticas GPO (ámbitos Máquina y Usuario)</strong></summary>

![Consola Linux GPO — Ámbito Máquina](docs/screenshots/gpo-console-machine.png)
*Configuración de Máquina: energía/seguridad, Baloo específico de KDE, grupos `sudo` AD, impresoras CUPS IPP Everywhere, Flatpak declarativo, SDDM, vínculos, inventario de 6 equipos, addons y extensiones.*

![Consola Linux GPO — Ámbito Usuario](docs/screenshots/gpo-console-user.png)
*Configuración de Usuario: controles comunes KDE y GNOME, Kiosk/KCMs de KDE, políticas de Chrome/Brave/Edge/Firefox, fondos, recursos SMB3/NFSv4 y Redirección de Carpetas con `mount --bind`.*

</details>

---

## Arquitectura

```mermaid
flowchart TB
    subgraph CORE["Núcleo linux-ad-gpo (Debian 13 — 100% Neutral)"]
        direction TB
        AD["Samba 4 AD DC<br/>LDAP/LDAPS · Kerberos · DNS Interno :53 · SYSVOL · Chrony NTP"]
        API["linux-ad-gpo-api (HTTPS :8760)<br/>Motor GPO por DN/OU · Inventario · Fondos · Avatares AD · Directorio"]
        SEC["Seguridad y Auditoría<br/>CA Interna (pki/ca.pem) · Tokens por Rol (tokens.d/) · Audit JSONL"]
        UI["Consola Web Cockpit (:9090, PatternFly 6, EN/ES)<br/>Core: ad-directory · plasma-gpo<br/>Addons opcionales: gpo-wizard · client-deploy"]
        AD <--> API
        SEC --> API
        AD <--> UI
        API <--> UI
    end

    subgraph EXTS["Ecosistema de Extensiones (Contract v1)"]
        direction TB
        EXT1["Extensión #1: aulawatch<br/>Monitoreo Multi-Aula + noVNC + Portal Docente HTTPS (:8443)"]
        EXTN["Extensiones externas<br/>Soporte Remoto · Activos/CMDB · Cuotas · SIEM"]
    end

    subgraph CLIENTS["Estaciones Linux Multi-Distro (KDE Plasma 6 y GNOME)"]
        direction TB
        SSSD["SSSD (ad_server explícito + dyndns_update=True + Avahi *.local)"]
        AGENT["linux-ad-gpo-agent (PAM + timer 30s + worker Flatpak)<br/>Hooks *.d/: xdg-layers.d · firefox-policies.d · guards · polkit · inventory.d"]
        EXTAG["Agentes de extensiones opcionales<br/>Composición por hooks *.d/ sin colisiones"]
    end

    EXT1 -- "HTTPS + token extension:read" --> API
    EXTN -. "Contract v1" .-> API
    SSSD <--> AD
    AGENT -- "HTTPS + token agent" --> API
    EXTAG -. "Hooks cliente *.d/" .-> AGENT
```

---

## Qué incluye `v2.2.0`

### 1. Administración Web en Cockpit (`https://<dc>:9090`, EN/ES, Claro/Oscuro PatternFly 6)
- **`ad-directory` (Core):** gestión completa de Active Directory — Usuarios, Grupos, OUs, Equipos (mover OU, activar/deshabilitar con cuarentena real, eliminar), importación masiva CSV/Excel, política de contraseñas, atributos UNIX RFC2307 (`uidNumber`/`gidNumber`), restricción de estaciones (`userWorkstations`) y **fotos de perfil AD (`thumbnailPhoto`)** con recorte cuadrado automático a 256×256 JPEG en el navegador.
- **`plasma-gpo` (Core):** editor jerárquico de GPOs (`Máquina` y `Usuario`, herencia tri-estado `Activado` / `Desactivado` / `Sin definir`, buscador en vivo de Flathub, biblioteca de fondos con modos *Rellenar / Ajustar / Centrar / Estirar*, inventario de flota y vista de extensiones registradas).
- **`gpo-wizard` (Addon opcional):** asistente guiado para crear políticas iniciales (también carga `wizard_presets` publicados por extensiones Contract v1).
- **`client-deploy` (Addon opcional):** desplegador y actualizador SSH remoto con descubrimiento en LAN (SSH/mDNS), cuenta de servicio solo por llave `linux-ad-gpo-deploy`, selección múltiple (*Encolar todos en línea*), paginación de 25 filas y casillas de despliegue para extensiones Contract v1.

### 2. Motor de Políticas y Agente Multi-Distribución
Orden determinista de precedencia:
1. **Ámbito Máquina:** `OU Raíz → … → OU Hoja → Grupo de Equipos → Equipo`
2. **Ámbito Usuario:** `OU Raíz → … → OU Hoja → Grupo de Usuarios → Usuario`

Dominios de política con reversión limpia (*zero tattooing*):
- **KDE Plasma 6 Kiosk y UX:** capas XDG reversibles por usuario (`kdeglobals` con `[$i]`), `kscreenlockerrc`, ocultación de `.desktop`, tema SDDM (`dark` / `light` / `split`) y fondos de pantalla aplicados en vivo sin cerrar sesión.
- **Backend nativo GNOME `dconf`:** `/etc/dconf/db/gpo.d/` autodetectado en equipos GNOME (no-op en equipos solo KDE), respetando GDM intacto.
- **Navegadores gestionados:** políticas corporativas para Google Chrome, Chromium, **Brave**, **Microsoft Edge**, Mozilla Firefox / Firefox ESR / LibreWolf (listas de URLs, incógnito, DevTools, extensiones, DoH, SafeSearch, página de inicio, marcadores y ocultación de Epiphany).
- **Grupos `sudo` declarativos (`Máquina`):** escribe `/etc/sudoers.d/50-linux-ad-gpo` (`0440 root:root`) validado estrictamente con `visudo -cf` antes de reemplazar atómicamente.
- **Impresoras CUPS IPP Everywhere (`Máquina`):** colas sin drivers (`ipp://`/`ipps://`/`socket://`/`lpd://`), impresora por defecto y limpieza automática solo de las colas gestionadas por GPO.
- **Recursos compartidos SMB3/NFSv4 y Redirección de Carpetas con `mount --bind` (`Usuario`):**
  - Recursos Samba desacoplados en el DC (`linux-ad-gpo-share` con herencia POSIX + NTACL) o cualquier servidor de archivos SMB/NFS externo.
  - Redirección selectiva (`Escritorio`, `Documentos`, `Descargas`, `Imágenes`, `Música`, `Vídeos`) mediante **`mount --bind` del kernel** sobre la carpeta XDG real de cada idioma (`~/Documentos` o `~/Documents`) — funciona en Dolphin, GNOME Files, Flatpak, LibreOffice, navegadores y consola, con respaldo offline y desmontaje limpio.
- **Fotos de perfil AD (`thumbnailPhoto`):** servidas por `GET /api/v1/users/<user>/photo` (`ETag` + `user_photo_sha256`) y sincronizadas vía AccountsService D-Bus (`SetIconFile`) + `~/.face.icon` en Plasma 6, GNOME y GDM.
- **Aplicaciones Flatpak declarativas (`Máquina`):** `install` / `absent` / `unset` ejecutados en segundo plano a prioridad mínima (`linux-ad-gpo-flatpak.service`).
- **Sistema, cuarentena, seguridad y energía:** `faillock`, anti-suspensión, bloqueo de Bluetooth, bloqueo USB por Polkit, apagado diario programado, scripts de inicio tri-estado, cambio de clave vencida en SDDM/GDM, cuarentena real de equipos deshabilitados (expulsa sesiones AD y limpia caché offline de SSSD), HTTPS `:8760` con CA interna, tokens SHA-256 por rol (`tokens.d/`) y `audit.jsonl`.

---

## Inicio rápido (3 comandos)

### 1. Instalar el servidor (Debian 13 Trixie)

```bash
git clone https://github.com/javobqcol/linux-ad-gpo.git
sudo ./linux-ad-gpo/server/install.sh --lang es
```

> **¿Ya tienes un Samba 4 AD DC en producción?** `server/install.sh` detecta `/var/lib/samba/private/sam.ldb`, conserva intacto todo tu directorio actual y arranca con el almacén de GPOs vacío hasta que decidas vincular políticas en Cockpit.

### 2. Activar addons opcionales y extensiones

```bash
# Activar addons opcionales de Cockpit (o desde el interruptor dentro de Cockpit)
sudo linux-ad-gpo-addon enable gpo-wizard
sudo linux-ad-gpo-addon enable client-deploy

# Opcional: instalar una extensión Contract v1 (ej. aulawatch para aulas)
sudo linux-ad-gpo-ext install https://github.com/javobqcol/aulawatch.git
```

### 3. Opcional: crear recurso por usuario para Redirección de Carpetas

> **Nunca** uses `--mode rw` para `[Users]` — usa siempre **`--mode per-user`** (aislamiento estricto CREATOR-OWNER). Guía completa (en inglés) en [docs/SHARES-AND-BACKUP.md](docs/SHARES-AND-BACKUP.md).

```bash
sudo linux-ad-gpo-share add Users --mode per-user --group "Domain Users" --comment "Carpetas de usuario"
sudo linux-ad-gpo-share list
```

### 4. Desplegar estaciones (desde Cockpit o CLI)

Usa **Cockpit (`https://<IP-DC>:9090`) → Despliegue de Clientes** (*Descubrir en LAN* → marcar equipos → *Ejecutar despliegue*), o por consola:

```bash
./client/deploy.sh --fetch-creds
./client/deploy.sh --host 10.0.10.50,10.0.10.51 --ssh-user admin --tasks ad-join,base,agent,ssh-key
```

---

## Matriz de soporte (KDE Plasma 6 y GNOME)

Verificado en vivo en **Arch Linux**, **Fedora (SELinux Enforcing)**, **Debian 13 / Kubuntu** y **openSUSE Tumbleweed**:

- **KDE Plasma 6 + SDDM:** soporte completo nivel 1 (capas XDG Kiosk, bloqueo de KCMs, tema/fondo SDDM, fondos de escritorio/bloqueo, cambio de clave vencida, navegadores, recursos de red, redirección de carpetas `mount --bind`, `sudo_groups`, CUPS, Flatpak y fotos de perfil AD).
- **GNOME + GDM:** soporte nativo limpio vía `/etc/dconf/db/gpo.d/` respetando GDM (fondos de escritorio/bloqueo, escalado, bloqueo de ajustes, navegadores, recursos de red, redirección de carpetas `mount --bind`, `sudo_groups`, CUPS, Flatpak, fotos de perfil AD y cambio de clave vencida por PAM).

Consulta el detalle honesto regla por regla en [docs/DE-SUPPORT-MATRIX.md](docs/DE-SUPPORT-MATRIX.md).

---

## Red, DNS y descubrimiento en LAN

1. **DNS interno autoritativo (Samba 4):** responde en `:53` para tu dominio AD (rechaza `.local`) con reenvío externo y zona inversa PTR automática.
2. **Registro DNS automático (`dyndns_update = True`):** SSSD actualiza los registros `A` y `PTR` de cada estación mediante Kerberos GSS-TSIG (`ad_server` explícito para `c-ares 1.34+`), compatible con cualquier router DHCP externo (MikroTik, pfSense, Ubiquiti, Cisco, libvirt).
3. **Avahi / mDNS (`*.local`):** permanece activo para resolver impresoras de red y dispositivos fuera del dominio.
4. **Inventario central de MACs:** reportado por cada agente en `POST /api/v1/inventory` para Wake-on-LAN y extensiones CMDB.

---

## Plataforma abierta de extensiones (`Contract v1`)

`linux-ad-gpo` nunca referencia productos externos en el núcleo. Toda extensión se acopla mediante [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md):

| Capa | Interfaz | Comportamiento |
|---|---|---|
| **Descubrimiento servidor** | `/etc/linux-ad-gpo/server.conf` + `/etc/linux-ad-gpo/pki/ca.pem` | Descubrimiento de dominio, DC, API y CA |
| **Registro servidor** | `/etc/linux-ad-gpo/extensions.d/<ext>.json` + `linux-ad-gpo-ext` | Metadatos, salud, `wizard_presets` y hook `client_deploy` |
| **Core REST API** | `GET /api/v1/{directory/*,inventory,extensions,users/<u\>/photo}` | Acceso acotado `extension:read` |
| **Capas XDG cliente** | `/etc/linux-ad-gpo/xdg-layers.d/*.conf` | Superposiciones Plasma 6 ordenadas (`20-ext` sobre `50-core`) |
| **Navegadores cliente** | Chrome `managed/*.json` + `/run/linux-ad-gpo/firefox-policies.d/*.json` | Fusión atómica de políticas sin pisar el núcleo |
| **Guardias de ejecución** | `/run/linux-ad-gpo/guards/$USER/<app>.<owner>` | Wrappers reversibles no destructivos (`*.core`, `*.<ext>`) |
| **Polkit cliente** | `/etc/polkit-1/rules.d/20-<ext>-*.rules` antes de `49-linux-ad-gpo-*` | Autorización USB/dispositivos encadenada |
| **Inventario cliente** | `/run/linux-ad-gpo/inventory.d/<ext>.json` | Telemetría fusionada bajo `extensions{}` |

- **Extensión de referencia #1:** [`aulawatch`](https://github.com/javobqcol/aulawatch) — monitoreo multi-aula, modos Examen/Atención, control remoto noVNC y Portal Docente HTTPS independiente (`:8443`).

---

## Herramientas CLI, puertos, rutas y systemd

Todos los comandos incluyen `--help` con ejemplos y el servidor instala **`man linux-ad-gpo(8)`** (con aliases para cada subcomando `linux-ad-gpo-*`):

| Comando | Función |
|---|---|
| `linux-ad-gpo-token` | Crear, listar y revocar tokens API SHA-256 (`agent`, `extension:read`, `admin`) |
| `linux-ad-gpo-share` | Gestionar recursos Samba desacoplados en `/etc/samba/shares.d/` con POSIX + NTACL |
| `linux-ad-gpo-addon` | Activar o desactivar addons opcionales de Cockpit (`gpo-wizard`, `client-deploy`) |
| `linux-ad-gpo-ext` | Listar, verificar salud, instalar y desinstalar extensiones Contract v1 |
| `linux-ad-gpo-sync` | Ejecutar sincronización GPO en cliente (`--pam`, `--merge-firefox`, `--flatpak`, `--check-usb`) |
| `tools/verify-gpo.py` | Verificador automático de cumplimiento en la estación (`--json`) |

| Componente | Puertos / Rutas / Unidades |
|---|---|
| **Samba 4 AD DC** | DNS `53`, Kerberos `88`, NTP `123`, LDAP `389`, SMB `445`, LDAPS `636` · `samba-ad-dc.service`, `chrony.service` |
| **Core REST API** | HTTPS `8760/tcp` · `/opt/linux-ad-gpo/server/api/`, `/etc/linux-ad-gpo/` · `linux-ad-gpo-api.service` |
| **Consola Cockpit** | HTTPS `9090/tcp` · `/usr/share/cockpit/{ad-directory,plasma-gpo}/`, `/opt/linux-ad-gpo/cockpit-addons/` · `cockpit.socket` |
| **Almacén y auditoría** | `/var/lib/samba/sysvol/<DOMAIN>/linux-gpo/`, `/var/lib/linux-ad-gpo/inventory/`, `/srv/samba/wallpapers/`, `/var/log/linux-ad-gpo/audit.jsonl` |
| **Agente cliente** | `/etc/linux-ad-gpo/`, `/usr/local/lib/linux-ad-gpo/`, `/run/linux-ad-gpo/`, `/var/cache/linux-ad-gpo/` · `linux-ad-gpo-sync.{service,timer}`, `linux-ad-gpo-flatpak.service` |

---

## Pruebas en máquinas virtuales (KVM · VirtualBox · VMware)

Puedes evaluar toda la plataforma en un solo PC (**8–16 GB RAM**) sin tocar tu red real:

```bash
# 1. Crear red NAT+DHCP 'gpo-v2-net' + DC Debian 13 cloud-init (10.10.0.10) en ~2 min
sudo ./tools/vm-lab/lab-dc01.sh up

# 2. Guardar snapshot limpio (reversible en cualquier momento con 'reset')
ssh -o StrictHostKeyChecking=accept-new admin@10.10.0.10 "cloud-init status --wait || true"
sudo ./tools/vm-lab/lab-dc01.sh snapshot

# 3. Crear clientes de escritorio en 'gpo-v2-net'
sudo ./tools/vm-lab/lab-client.sh create v2-wkst01 /ruta/a/distro.iso
```

### Opción 2: VirtualBox

1. **Red NAT:** *Archivo → Herramientas → Administrador de red → Redes NAT → Crear* (`gpo-v2-net`, `10.10.0.0/24`, **DHCP activo**, puerta de enlace `10.10.0.1`).
   - Reenvío de puertos opcional desde el host hacia `10.10.0.10`: TCP `9090` (Cockpit), `8760` (API Core), `8443` (AulaWatch opcional).
2. **`dc01` (Debian 13 Trixie):** 2 vCPU, 2–4 GB RAM, 30 GB disco, red **`gpo-v2-net`**, IP estática `10.10.0.10/24`, gateway `10.10.0.1`, DNS `1.1.1.1`. Snapshot `clean-base` → `sudo ./server/install.sh --lang es`.
3. **Clientes:** 2+ vCPU, 4 GB RAM, 30+ GB disco, red **`gpo-v2-net`** (DHCP), `sshd` activo y DNS apuntando a `10.10.0.10`. Snapshot `clean-base` → Cockpit **Client Deploy** o `./client/deploy.sh`.

### Opción 3: VMware Workstation / Player / ESXi

1. **Red NAT aislada:** *Edit → Virtual Network Editor → Add Network* (ej. `VMnet10`), subred `10.10.0.0/24`, **NAT activo** (gateway típico `10.10.0.2`), **DHCP activo** (`10.10.0.100–200`), reenvío opcional `9090`/`8760`/`8443` → `10.10.0.10`.
2. **`dc01` (Debian 13 Trixie):** 2 vCPU, 2–4 GB RAM, 30 GB disco, NIC en **`VMnet10`**, IP estática `10.10.0.10/24`, gateway `10.10.0.2`. Snapshot `clean-base` → `sudo ./server/install.sh --lang es`.
3. **Clientes:** 2+ vCPU, 4 GB RAM, 30+ GB disco, NIC en **`VMnet10`** (DHCP), `openssh-server` y `open-vm-tools-desktop` instalados. Snapshot `clean-base` → despliegue con Cockpit **Client Deploy** o `./client/deploy.sh`.

---

## Alcance honesto y hoja de ruta v2.2

Lo que `v2.2.0` **no** incluye todavía de forma intencional (registrado en [docs/BACKLOG.md](docs/BACKLOG.md)):
- **`plasma-login-manager`:** se mantiene SDDM en KDE hasta que KDE upstream resuelva `#515108` (ocultar lista de usuarios en flotas AD) y `#49` (`PAM_NEW_AUTHTOK_REQD`).
- **Fondo de login en GDM:** GNOME Shell no expone una clave `dconf` oficial para el fondo de GDM sin parchear GResources binarios; `linux-ad-gpo` evita hacks frágiles a propósito.
- **Instalador multi-rol (`--role additional-dc` y `--role fileserver`):** planeado para `v2.2` — une un DC par adicional (con replicación SYSVOL + `idmap.ldb`) o un servidor de archivos miembro de dominio dedicado con Samba + `winbind` (el agente ya soporta failover multi-DC por `DC_SERVERS` y las GPOs ya montan servidores SMB/NFS externos).
- **Sincronización offline asíncrona (*Roaming Light*):** planeada para `v2.2` en redes Wi-Fi inestables donde un montaje SMB3/NFSv4 en vivo no conviene.

---

## Pruebas y licencia

- [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md) — Estado actual y comandos de verificación
- [docs/SHARES-AND-BACKUP.md](docs/SHARES-AND-BACKUP.md) — Recursos Samba (`--mode per-user`), Redirección de Carpetas y Respaldo HTTPS (en inglés)
- [docs/CONTRACT-V1.md](docs/CONTRACT-V1.md) — Especificación del Contrato de Extensiones v1
- [docs/DE-SUPPORT-MATRIX.md](docs/DE-SUPPORT-MATRIX.md) — Matriz de soporte KDE Plasma 6 vs. GNOME
- [docs/adr/ADR-001-platform-and-extension-contract.md](docs/adr/ADR-001-platform-and-extension-contract.md) — Registro de decisiones de arquitectura

```bash
# Ejecutar los 91 tests unitarios y de integración HTTP (sin dependencias externas)
python3 -m unittest discover -s tests -v
```

Licenciado bajo **GNU General Public License v3.0 o posterior** ([LICENSE](LICENSE)).
