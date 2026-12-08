#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Fast KVM/QEMU lab server provisioner for linux-ad-gpo (Debian 13 Trixie cloud-init).
#
# Enterprise single-NIC DC topology:
#   - Libvirt network 'gpo-v2-net' acts as the external router (10.10.0.1/24):
#       * NAT to internet for all lab VMs
#       * External DHCP (10.10.0.50 - 10.10.0.200) handing out DNS=10.10.0.10 (dc01)
#   - VM 'v2-dc01' has 1 NIC on 'gpo-v2-net' with fixed IP 10.10.0.10/24:
#       * Direct SSH, Cockpit (:9090), GPO API (:8760), and extensions (:8443) from host
#       * No DHCP server or NAT needed on dc01; clients update AD DNS via SSSD dyndns_update
#
# Usage:
#   sudo ./tools/vm-lab/lab-dc01.sh up          # Recreate network if needed, boot v2-dc01
#   sudo ./tools/vm-lab/lab-dc01.sh snapshot    # Create compact 'clean-base' snapshot
#   sudo ./tools/vm-lab/lab-dc01.sh reset       # Revert v2-dc01 to 'clean-base' snapshot
#   sudo ./tools/vm-lab/lab-dc01.sh ip          # Show DC IP & SSH command
#   sudo ./tools/vm-lab/lab-dc01.sh destroy     # Remove v2-dc01 VM and its disk
set -euo pipefail

VM_NAME="${VM_NAME:-v2-dc01}"
VM_RAM_MB="${VM_RAM_MB:-2048}"
VM_VCPUS="${VM_VCPUS:-2}"
VM_DISK_GB="${VM_DISK_GB:-25}"
LAB_NET="${LAB_NET:-gpo-v2-net}"
ROUTER_IP="${ROUTER_IP:-10.10.0.1}"
DC_IP="${DC_IP:-10.10.0.10}"
DHCP_START="${DHCP_START:-10.10.0.50}"
DHCP_END="${DHCP_END:-10.10.0.200}"
DC_MAC="${DC_MAC:-52:54:00:20:00:10}"
LAB_USER="${LAB_USER:-admin}"
LAB_PASS="${LAB_PASS:-admin}"
IMAGES_DIR="${IMAGES_DIR:-/var/lib/libvirt/images}"
BASE_DIR="${IMAGES_DIR}/base"
CLOUD_IMG_NAME="debian-13-genericcloud-amd64.qcow2"
CLOUD_BASE_URL="https://cloud.debian.org/images/cloud/trixie/latest"
VM_DISK="${IMAGES_DIR}/${VM_NAME}.qcow2"
SEED_ISO="${IMAGES_DIR}/${VM_NAME}-cidata.iso"

die() { echo "ERROR: $*" >&2; exit 1; }
info() { echo "==> $*"; }

require_root() {
    [ "${EUID:-$(id -u)}" -eq 0 ] || die "Run with sudo: sudo $0 $*"
}

require_tools() {
    local t
    for t in virsh virt-install qemu-img xorriso curl sha512sum; do
        command -v "$t" >/dev/null 2>&1 || die "Missing required tool: $t"
    done
}

ensure_lab_network() {
    local needs_define=0
    if ! virsh net-info "$LAB_NET" >/dev/null 2>&1; then
        needs_define=1
    elif ! virsh net-dumpxml "$LAB_NET" 2>/dev/null | grep -q "address='${ROUTER_IP}'"; then
        info "Reconfiguring '${LAB_NET}' as NAT + external DHCP router (${ROUTER_IP}/24)..."
        virsh net-destroy "$LAB_NET" >/dev/null 2>&1 || true
        virsh net-undefine "$LAB_NET" >/dev/null 2>&1 || true
        needs_define=1
    fi

    if [ "$needs_define" = "1" ]; then
        info "Creating libvirt router network '${LAB_NET}' (NAT + DHCP ${DHCP_START}-${DHCP_END}, DNS=${DC_IP})..."
        local net_xml
        net_xml=$(mktemp)
        cat << EOF_NET > "$net_xml"
<network xmlns:dnsmasq='http://libvirt.org/schemas/network/dnsmasq/1.0'>
  <name>${LAB_NET}</name>
  <forward mode='nat'/>
  <ip address='${ROUTER_IP}' netmask='255.255.255.0'>
    <dhcp>
      <range start='${DHCP_START}' end='${DHCP_END}'/>
      <host mac='${DC_MAC}' name='dc01' ip='${DC_IP}'/>
    </dhcp>
  </ip>
  <dnsmasq:options>
    <dnsmasq:option value='dhcp-option=option:dns-server,${DC_IP}'/>
  </dnsmasq:options>
</network>
EOF_NET
        virsh net-define "$net_xml"
        rm -f "$net_xml"
    fi

    virsh net-autostart "$LAB_NET" >/dev/null 2>&1 || true
    virsh net-start "$LAB_NET" >/dev/null 2>&1 || true
}

download_base_image() {
    mkdir -p "$BASE_DIR"
    chattr +C "$BASE_DIR" 2>/dev/null || true
    local base_img="${BASE_DIR}/${CLOUD_IMG_NAME}"
    local sums_file="${BASE_DIR}/SHA512SUMS.trixie"

    if [ ! -s "$base_img" ]; then
        info "Downloading official Debian 13 (Trixie) cloud image..."
        curl -fL --progress-bar "${CLOUD_BASE_URL}/SHA512SUMS" -o "$sums_file"
        curl -fL --progress-bar "${CLOUD_BASE_URL}/${CLOUD_IMG_NAME}" -o "${base_img}.part"
        mv "${base_img}.part" "$base_img"
        info "Verifying SHA-512 checksum..."
        (cd "$BASE_DIR" && grep " ${CLOUD_IMG_NAME}\$" "$sums_file" | sha512sum -c -)
        chmod 0644 "$base_img"
    else
        info "Reusing cached base image: ${base_img}"
    fi
}

detect_ssh_pubkey() {
    local caller_home=""
    if [ -n "${SUDO_USER:-}" ]; then
        caller_home=$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)
    fi
    [ -z "$caller_home" ] && caller_home="$HOME"
    local key
    for key in "${caller_home}/.ssh/id_ed25519.pub" "${caller_home}/.ssh/id_rsa.pub"; do
        if [ -r "$key" ]; then
            cat "$key"
            return 0
        fi
    done
    return 0
}

build_cloud_init_iso() {
    local tmpdir pubkey ssh_block=""
    tmpdir=$(mktemp -d)
    pubkey=$(detect_ssh_pubkey || true)
    if [ -n "$pubkey" ]; then
        ssh_block=$(printf "    ssh_authorized_keys:\n      - %s\n" "$pubkey")
        info "Injecting SSH public key for '${LAB_USER}'."
    fi

    cat << EOF_META > "${tmpdir}/meta-data"
instance-id: ${VM_NAME}
local-hostname: dc01
EOF_META

    cat << EOF_USER > "${tmpdir}/user-data"
#cloud-config
hostname: dc01
manage_etc_hosts: true
ssh_pwauth: true
chpasswd:
  expire: false
  users:
    - name: ${LAB_USER}
      password: ${LAB_PASS}
      type: text
users:
  - name: ${LAB_USER}
    groups: [sudo]
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: false
${ssh_block}
package_update: true
packages:
  - qemu-guest-agent
  - git
  - curl
runcmd:
  - systemctl enable --now qemu-guest-agent
EOF_USER

    cat << EOF_NETCFG > "${tmpdir}/network-config"
version: 2
ethernets:
  eth0:
    match:
      macaddress: "${DC_MAC}"
    dhcp4: false
    addresses:
      - ${DC_IP}/24
    routes:
      - to: default
        via: ${ROUTER_IP}
    nameservers:
      addresses:
        - 1.1.1.1
        - 8.8.8.8
EOF_NETCFG

    rm -f "$SEED_ISO"
    xorriso -as genisoimage \
        -output "$SEED_ISO" \
        -volid cidata \
        -joliet -rock \
        "${tmpdir}/user-data" "${tmpdir}/meta-data" "${tmpdir}/network-config" \
        >/dev/null 2>&1
    chmod 0644 "$SEED_ISO"
    rm -rf "$tmpdir"
}

cmd_up() {
    require_tools
    ensure_lab_network
    if virsh dominfo "$VM_NAME" >/dev/null 2>&1; then
        info "VM '${VM_NAME}' already exists. Starting it..."
        virsh start "$VM_NAME" >/dev/null 2>&1 || true
        cmd_ip
        return 0
    fi

    download_base_image
    info "Creating standalone ${VM_DISK_GB}G disk '${VM_DISK}' (preserving Btrfs +C NoCOW)..."
    rm -f "$VM_DISK"
    qemu-img convert -O qcow2 "${BASE_DIR}/${CLOUD_IMG_NAME}" "$VM_DISK"
    qemu-img resize "$VM_DISK" "${VM_DISK_GB}G" >/dev/null
    chmod 0600 "$VM_DISK"

    info "Generating cloud-init seed ISO (${SEED_ISO})..."
    build_cloud_init_iso

    info "Creating and starting VM '${VM_NAME}' (${VM_VCPUS} vCPU, ${VM_RAM_MB} MB RAM, 1 NIC @ ${DC_IP})..."
    virt-install \
        --name "$VM_NAME" \
        --memory "$VM_RAM_MB" \
        --vcpus "$VM_VCPUS" \
        --machine q35 \
        --cpu host-passthrough \
        --osinfo debian13 \
        --disk "path=${VM_DISK},format=qcow2,bus=virtio,discard=unmap" \
        --disk "path=${SEED_ISO},format=raw,bus=virtio,readonly=on" \
        --network "network=${LAB_NET},model=virtio,mac=${DC_MAC}" \
        --channel unix,target_type=virtio,name=org.qemu.guest_agent.0 \
        --graphics spice \
        --console pty,target_type=serial \
        --import \
        --noautoconsole

    info "Waiting for SSH on ${DC_IP} (up to 90s)..."
    local i ready=0
    for i in $(seq 1 45); do
        if timeout 2 bash -c "exec 3<>/dev/tcp/${DC_IP}/22" 2>/dev/null; then
            ready=1
            break
        fi
        sleep 2
    done

    echo ""
    if [ "$ready" = "1" ]; then
        info "VM '${VM_NAME}' is UP!"
        echo "  DC IP:     ${DC_IP}/24  (gateway/router: ${ROUTER_IP}, network: ${LAB_NET})"
        echo "  SSH:       ssh ${LAB_USER}@${DC_IP}   (password: ${LAB_PASS})"
        echo "  Cockpit:   https://${DC_IP}:9090      (once Hito 2 is installed)"
    else
        info "VM started, still booting. Check connectivity with: ssh ${LAB_USER}@${DC_IP}"
    fi
}

cmd_ip() {
    echo "DC IP: ${DC_IP}/24 (gateway: ${ROUTER_IP}, net: ${LAB_NET})  |  SSH: ssh ${LAB_USER}@${DC_IP} (password: ${LAB_PASS})"
}

cmd_snapshot() {
    local snap="${1:-clean-base}"
    virsh dominfo "$VM_NAME" >/dev/null 2>&1 || die "VM '${VM_NAME}' does not exist."
    if virsh snapshot-info "$VM_NAME" "$snap" >/dev/null 2>&1; then
        info "Replacing existing snapshot '${snap}'..."
        virsh snapshot-delete "$VM_NAME" "$snap"
    fi
    local was_running=0
    if [ "$(virsh domstate "$VM_NAME" 2>/dev/null || true)" = "running" ]; then
        was_running=1
        info "Shutting down '${VM_NAME}' cleanly for a compact snapshot..."
        virsh shutdown "$VM_NAME" >/dev/null 2>&1 || true
        local i
        for i in $(seq 1 30); do
            [ "$(virsh domstate "$VM_NAME" 2>/dev/null || true)" = "shut off" ] && break
            sleep 1
        done
        [ "$(virsh domstate "$VM_NAME" 2>/dev/null || true)" = "shut off" ] || virsh destroy "$VM_NAME" >/dev/null 2>&1 || true
    fi
    # Detach cloud-init raw seed disk so internal qcow2 snapshots always succeed
    virsh detach-disk "$VM_NAME" vdb --config >/dev/null 2>&1 || true
    info "Creating snapshot '${snap}' of '${VM_NAME}'..."
    virsh snapshot-create-as "$VM_NAME" "$snap" --description "Clean Debian 13 base (single NIC ${DC_IP})"
    if [ "$was_running" = "1" ]; then
        virsh start "$VM_NAME" >/dev/null 2>&1 || true
    fi
    info "Snapshot '${snap}' ready."
}

cmd_reset() {
    local snap="${1:-clean-base}"
    virsh dominfo "$VM_NAME" >/dev/null 2>&1 || die "VM '${VM_NAME}' does not exist."
    info "Reverting '${VM_NAME}' to snapshot '${snap}'..."
    virsh snapshot-revert "$VM_NAME" "$snap" --running
    cmd_ip
}

cmd_destroy() {
    if virsh dominfo "$VM_NAME" >/dev/null 2>&1; then
        info "Destroying VM '${VM_NAME}'..."
        virsh destroy "$VM_NAME" >/dev/null 2>&1 || true
        virsh undefine "$VM_NAME" --snapshots-metadata --nvram >/dev/null 2>&1 \
            || virsh undefine "$VM_NAME" --snapshots-metadata >/dev/null 2>&1 || true
    fi
    rm -f "$VM_DISK" "$SEED_ISO"
    info "Removed '${VM_NAME}' and its disk (base cloud image kept cached in ${BASE_DIR})."
}

main() {
    local action="${1:-up}"
    shift || true
    require_root "$action" "$@"
    case "$action" in
        up)       cmd_up ;;
        ip)       cmd_ip ;;
        snapshot) cmd_snapshot "${1:-clean-base}" ;;
        reset)    cmd_reset "${1:-clean-base}" ;;
        destroy)  cmd_destroy ;;
        *)        die "Unknown action '${action}'. Use: up | ip | snapshot | reset | destroy" ;;
    esac
}

main "$@"
