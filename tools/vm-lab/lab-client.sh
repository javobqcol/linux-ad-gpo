#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Fast KVM/QEMU desktop client creator for linux-ad-gpo multi-distro testing.
# Connects a KDE Plasma 6 VM ONLY to the isolated lab network (gpo-v2-net).
#
# Usage:
#   sudo ./tools/vm-lab/lab-client.sh create <vm-name> <path-to-iso>
#   sudo ./tools/vm-lab/lab-client.sh snapshot <vm-name> [snap-name]
#   sudo ./tools/vm-lab/lab-client.sh reset <vm-name> [snap-name]
#   sudo ./tools/vm-lab/lab-client.sh destroy <vm-name>
set -euo pipefail

VM_RAM_MB="${VM_RAM_MB:-3072}"
VM_VCPUS="${VM_VCPUS:-2}"
VM_DISK_GB="${VM_DISK_GB:-25}"
LAN_NET="${LAN_NET:-gpo-v2-net}"
IMAGES_DIR="${IMAGES_DIR:-/var/lib/libvirt/images}"

die() { echo "ERROR: $*" >&2; exit 1; }
info() { echo "==> $*"; }

require_root() {
    [ "${EUID:-$(id -u)}" -eq 0 ] || die "Run with sudo: sudo $0 $*"
}

cmd_create() {
    local name="${1:-}" iso="${2:-}"
    [ -n "$name" ] && [ -n "$iso" ] || die "Usage: sudo $0 create <vm-name> <path-to-iso>"
    [ -r "$iso" ] || die "ISO not readable: ${iso}"
    virsh net-info "$LAN_NET" >/dev/null 2>&1 || die "Network '${LAN_NET}' not found. Run lab-dc01.sh up first."
    virsh net-start "$LAN_NET" >/dev/null 2>&1 || true

    local disk="${IMAGES_DIR}/${name}.qcow2"
    if virsh dominfo "$name" >/dev/null 2>&1; then
        die "VM '${name}' already exists. Destroy it first or choose another name."
    fi

    info "Creating ${VM_DISK_GB}G disk '${disk}'..."
    qemu-img create -f qcow2 "$disk" "${VM_DISK_GB}G" >/dev/null
    chmod 0600 "$disk"

    info "Creating desktop client VM '${name}' (${VM_VCPUS} vCPU, ${VM_RAM_MB} MB RAM, network: ${LAN_NET})..."
    # Legacy BIOS (no UEFI pflash) ensures internal libvirt snapshots work cleanly out of the box.
    virt-install \
        --name "$name" \
        --memory "$VM_RAM_MB" \
        --vcpus "$VM_VCPUS" \
        --cpu host-passthrough \
        --disk "path=${disk},format=qcow2,bus=virtio,discard=unmap" \
        --cdrom "$iso" \
        --osinfo detect=on,require=off \
        --network "network=${LAN_NET},model=virtio" \
        --video virtio \
        --graphics spice \
        --channel spicevmc \
        --channel unix,target_type=virtio,name=org.qemu.guest_agent.0 \
        --noautoconsole

    info "VM '${name}' created! Open virt-manager to complete KDE installation, enable sshd, then run:"
    echo "  sudo $0 snapshot ${name} clean-base"
}

cmd_snapshot() {
    local name="${1:-}" snap="${2:-clean-base}"
    [ -n "$name" ] || die "Usage: sudo $0 snapshot <vm-name> [snap-name]"
    if virsh snapshot-info "$name" "$snap" >/dev/null 2>&1; then
        virsh snapshot-delete "$name" "$snap"
    fi
    local was_running=0
    if [ "$(virsh domstate "$name" 2>/dev/null || true)" = "running" ]; then
        was_running=1
        info "Shutting down '${name}' cleanly for a compact snapshot..."
        virsh shutdown "$name" >/dev/null 2>&1 || true
        local i
        for i in $(seq 1 30); do
            [ "$(virsh domstate "$name" 2>/dev/null || true)" = "shut off" ] && break
            sleep 1
        done
        [ "$(virsh domstate "$name" 2>/dev/null || true)" = "shut off" ] || virsh destroy "$name" >/dev/null 2>&1 || true
    fi
    virsh snapshot-create-as "$name" "$snap" --description "Clean KDE Plasma 6 client before domain join"
    if [ "$was_running" = "1" ]; then
        virsh start "$name" >/dev/null 2>&1 || true
    fi
    info "Snapshot '${snap}' created for '${name}'."
}

cmd_reset() {
    local name="${1:-}" snap="${2:-clean-base}"
    [ -n "$name" ] || die "Usage: sudo $0 reset <vm-name> [snap-name]"
    virsh snapshot-revert "$name" "$snap" --running
    info "Reverted '${name}' to '${snap}'."
}

cmd_destroy() {
    local name="${1:-}"
    [ -n "$name" ] || die "Usage: sudo $0 destroy <vm-name>"
    if virsh dominfo "$name" >/dev/null 2>&1; then
        virsh destroy "$name" >/dev/null 2>&1 || true
        virsh undefine "$name" --snapshots-metadata --nvram >/dev/null 2>&1 \
            || virsh undefine "$name" --snapshots-metadata >/dev/null 2>&1 || true
    fi
    rm -f "${IMAGES_DIR}/${name}.qcow2"
    info "Removed '${name}' and its disk."
}

main() {
    local action="${1:-}"
    shift || true
    require_root "$action" "$@"
    case "$action" in
        create)   cmd_create "$@" ;;
        snapshot) cmd_snapshot "$@" ;;
        reset)    cmd_reset "$@" ;;
        destroy)  cmd_destroy "$@" ;;
        *)        die "Usage: sudo $0 {create|snapshot|reset|destroy} ..." ;;
    esac
}

main "$@"
