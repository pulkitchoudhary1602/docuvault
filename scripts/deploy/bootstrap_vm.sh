#!/usr/bin/env bash
# Prepares a new Ubuntu 22.04 or 24.04 server: Docker, a user for the app, firewall, swap, automatic
# security updates, and SSH only with keys. Running it again does no harm.
#
#   sudo bash bootstrap_vm.sh
#
# First make sure that you can log in with an SSH key. It's copied to the new user "deploy".
set -euo pipefail

DEPLOY_USER=deploy
APP_DIR=/opt/docuvault
SWAP_FILE=/swapfile

step() { echo; echo "--- $*"; }

fail() {
  echo "FAILED: $*" >&2
  exit 1
}

[[ $EUID -eq 0 ]] || fail "run it with sudo"
# shellcheck source=/dev/null
. /etc/os-release
[[ "$ID" == ubuntu && ("$VERSION_ID" == 22.04 || "$VERSION_ID" == 24.04) ]] \
  || fail "this is $PRETTY_NAME, not Ubuntu 22.04 or 24.04"

# Who ran this, and their SSH keys. Without keys, the last step would lock everyone out.
admin="${SUDO_USER:-root}"
admin_home="$(getent passwd "$admin" | cut -d: -f6)"
keys="$admin_home/.ssh/authorized_keys"
grep -qE '^[^#]*(ssh-|ecdsa-|sk-)' "$keys" 2> /dev/null || fail "$admin has no SSH key in $keys"

export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a

step "System updates"
apt-get update
apt-get -y -o Dpkg::Options::=--force-confold upgrade
apt-get -y install ca-certificates curl git openssl unattended-upgrades

step "Automatic security updates"
cat > /etc/apt/apt.conf.d/20auto-upgrades << 'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
systemctl enable --now unattended-upgrades

step "Docker"
# https://docs.docker.com/engine/install/ubuntu/
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc]" \
  "https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

step "User $DEPLOY_USER"
# No password and no sudo. But whoever may use Docker can become root with it.
id "$DEPLOY_USER" > /dev/null 2>&1 || adduser --disabled-password --gecos "" "$DEPLOY_USER"
usermod -aG docker "$DEPLOY_USER"
deploy_home="$(getent passwd "$DEPLOY_USER" | cut -d: -f6)"
install -d -m 0700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$deploy_home/.ssh"
if [[ ! -s "$deploy_home/.ssh/authorized_keys" ]]; then
  install -m 0600 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$keys" "$deploy_home/.ssh/authorized_keys"
fi
install -d -m 0750 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$APP_DIR"

step "Swap"
if [[ -z "$(swapon --show --noheadings)" ]]; then
  if [[ ! -e "$SWAP_FILE" ]]; then
    fallocate -l 2G "$SWAP_FILE"
    chmod 600 "$SWAP_FILE"
    mkswap "$SWAP_FILE"
  fi
  swapon "$SWAP_FILE"
  grep -q "^$SWAP_FILE " /etc/fstab || echo "$SWAP_FILE none swap sw 0 0" >> /etc/fstab
fi
echo "vm.swappiness=10" > /etc/sysctl.d/99-docuvault.conf
sysctl --quiet --load /etc/sysctl.d/99-docuvault.conf
swapon --show

step "Firewall"
if [[ "$(cat /sys/class/dmi/id/chassis_asset_tag 2> /dev/null)" == OracleCloud.com ]]; then
  # Its images have their own firewall rules, which the disk needs. ufw can make the server
  # unable to start.
  echo "Oracle Cloud: keeping the existing firewall, which only allows SSH. (The ports that"
  echo "Docker publishes don't go through it.)"
else
  apt-get -y install ufw
  ufw default deny incoming
  ufw default allow outgoing
  ufw allow 22/tcp
  ufw allow 80/tcp
  ufw allow 443/tcp
  ufw allow 443/udp
  ufw --force enable
  ufw status
fi

step "SSH only with keys"
if [[ "$admin" == root ]]; then root_login=prohibit-password; else root_login=no; fi
# The first file that contains a setting wins, hence the 00.
cat > /etc/ssh/sshd_config.d/00-docuvault.conf << EOF
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
PermitRootLogin $root_login
EOF
mkdir -p /run/sshd
if ! sshd -t; then
  rm /etc/ssh/sshd_config.d/00-docuvault.conf
  fail "the SSH settings are wrong, so they were removed again"
fi
systemctl try-reload-or-restart ssh

step "Done"
echo "BEFORE you close this window, check in another one that you can log in as $DEPLOY_USER."
if [[ -e /var/run/reboot-required ]]; then
  echo "The updates need a restart: sudo reboot"
fi
