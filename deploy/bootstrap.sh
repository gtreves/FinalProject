#!/usr/bin/env bash
#
# Prepare a fresh Ubuntu 24.04 EC2 instance to run the Store Support Agent.
# Installs Docker, adds swap, and enables Docker at boot. Safe to re-run.
#
#   curl -fsSL -o bootstrap.sh <raw-url> && bash bootstrap.sh
#
set -euo pipefail

SWAP_SIZE="${SWAP_SIZE:-2G}"
SWAP_FILE=/swapfile
TARGET_USER="${SUDO_USER:-$(id -un)}"

log() { printf '\n==> %s\n' "$1"; }

if [[ $EUID -ne 0 ]]; then
	echo "Run with sudo: sudo bash $0" >&2
	exit 1
fi

log "Updating package lists"
apt-get update -qq
apt-get install -y -qq ca-certificates curl

# A 2 GB instance running four containers has enough headroom in normal use, but
# swap turns a transient spike during image build or index rebuild into a slow
# moment rather than an OOM kill.
if swapon --show=NAME --noheadings | grep -qx "$SWAP_FILE"; then
	log "Swap already active at $SWAP_FILE, skipping"
else
	log "Creating ${SWAP_SIZE} swap file"
	fallocate -l "$SWAP_SIZE" "$SWAP_FILE" || dd if=/dev/zero of="$SWAP_FILE" bs=1M count=2048
	chmod 600 "$SWAP_FILE"
	mkswap "$SWAP_FILE" >/dev/null
	swapon "$SWAP_FILE"
	grep -qxF "$SWAP_FILE none swap sw 0 0" /etc/fstab \
		|| echo "$SWAP_FILE none swap sw 0 0" >>/etc/fstab
fi

# Prefer RAM; use swap only under real pressure.
sysctl -q -w vm.swappiness=10
grep -qxF "vm.swappiness=10" /etc/sysctl.conf || echo "vm.swappiness=10" >>/etc/sysctl.conf

if command -v docker >/dev/null 2>&1; then
	log "Docker already installed ($(docker --version)), skipping"
else
	log "Installing Docker Engine and the Compose plugin"
	curl -fsSL https://get.docker.com | sh
fi

log "Enabling Docker at boot"
systemctl enable --now docker

if [[ "$TARGET_USER" != "root" ]]; then
	log "Adding $TARGET_USER to the docker group"
	usermod -aG docker "$TARGET_USER"
fi

log "Done"
cat <<EOF

Docker:  $(docker --version)
Compose: $(docker compose version --short 2>/dev/null || echo 'unavailable')
Swap:    $(free -h | awk '/Swap:/ {print $2}')

Log out and back in so the docker group applies, then follow deploy/DEPLOY.md.
EOF
