#!/usr/bin/env bash
# Create the tars-ai VM. Run this ON THE PROXMOX NODE.
#
# Kept in the repo so the VM can be rebuilt from scratch without archaeology.
set -euo pipefail

VMID="${VMID:-200}"
NAME="${NAME:-tars-ai}"
STORAGE="${STORAGE:-local-lvm}"
BRIDGE="${BRIDGE:-vmbr0}"
CORES="${CORES:-6}"          # ASR on CPU wants cores more than it wants RAM
MEMORY="${MEMORY:-8192}"
DISK="${DISK:-48G}"
IP="${IP:?set IP, e.g. 192.168.1.10/24}"
GATEWAY="${GATEWAY:?set GATEWAY, e.g. 192.168.1.1}"
SSHKEY="${SSHKEY:-/root/tars.pub}"
CIUSER="${CIUSER:-tars}"

IMAGE_URL="https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"
IMAGE="/var/lib/vz/template/iso/noble-server-cloudimg-amd64.img"

if [[ ! -f "$SSHKEY" ]]; then
  echo "No SSH public key at $SSHKEY." >&2
  echo "Put the contents of your tars.pub there first." >&2
  exit 1
fi

if qm status "$VMID" >/dev/null 2>&1; then
  echo "VM $VMID already exists. Pick another VMID or destroy it first." >&2
  exit 1
fi

[[ -f "$IMAGE" ]] || wget -O "$IMAGE" "$IMAGE_URL"

qm create "$VMID" \
  --name "$NAME" \
  --memory "$MEMORY" \
  --cores "$CORES" \
  --cpu host \
  --numa 1 \
  --net0 "virtio,bridge=$BRIDGE" \
  --scsihw virtio-scsi-single \
  --ostype l26 \
  --agent 1 \
  --serial0 socket \
  --vga serial0 \
  --tags tars

# Newer PVE renamed importdisk; accept either.
if qm disk import "$VMID" "$IMAGE" "$STORAGE" 2>/dev/null; then
  :
else
  qm importdisk "$VMID" "$IMAGE" "$STORAGE"
fi

qm set "$VMID" --scsi0 "$STORAGE:vm-$VMID-disk-0,discard=on,ssd=1"
qm set "$VMID" --ide2 "$STORAGE:cloudinit"
qm set "$VMID" --boot order=scsi0
qm disk resize "$VMID" scsi0 "$DISK"
qm set "$VMID" \
  --ciuser "$CIUSER" \
  --sshkeys "$SSHKEY" \
  --ipconfig0 "ip=$IP,gw=$GATEWAY" \
  --nameserver "$GATEWAY" \
  --ciupgrade 1

qm start "$VMID"

cat <<EOF

VM $VMID ($NAME) started on ${IP%%/*}.
Give cloud-init about a minute, then:

  ssh -i ~/.ssh/tars $CIUSER@${IP%%/*}
EOF
