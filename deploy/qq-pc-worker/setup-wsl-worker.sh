#!/usr/bin/env bash
set -euo pipefail

assets=/mnt/d/友情/Desktop/gpt/qq-codex-deploy/deploy/qq-pc-worker
sudo -n install -o root -g root -m 755 "$assets/../../infra/qq-context" /usr/local/bin/qq-context
skills_tmp="$(mktemp -d /tmp/qq-pc-skills.XXXXXX)"

if ! id -u qqcodex >/dev/null 2>&1; then
  sudo -n useradd --system --create-home --home-dir /home/qqcodex --shell /usr/sbin/nologin qqcodex
fi

sudo -n install -d -o qqcodex -g qqcodex -m 700 \
  /home/qqcodex/.codex /home/qqcodex/.hapi /home/qqcodex/.codex/skills \
  /srv/qqcodex/chats
sudo -n install -d -o root -g qqcodex -m 750 /etc/qq-pc-worker

scp -q -r -i /home/yangding/.ssh/id_ed25519 -o BatchMode=yes \
  root@8.162.24.147:/home/qqcodex/.codex/skills/.system \
  root@8.162.24.147:/home/qqcodex/.codex/skills/qq-astrbot-tools \
  root@8.162.24.147:/home/qqcodex/.codex/skills/qq-emoji-library \
  root@8.162.24.147:/home/qqcodex/.codex/skills/relay-imagegen \
  root@8.162.24.147:/home/qqcodex/.codex/skills/web-search \
  "$skills_tmp/"

sudo -n cp -a "$skills_tmp/." /home/qqcodex/.codex/skills/
sudo -n chown -R qqcodex:qqcodex /home/qqcodex/.codex/skills

sudo -n install -o root -g root -m 644 "$assets/qq-pc-tunnel.service" /etc/systemd/system/qq-pc-tunnel.service
sudo -n install -o root -g root -m 644 "$assets/hapi-runner-qq-pc.service" /etc/systemd/system/hapi-runner-qq-pc.service
sudo -n install -o root -g root -m 644 "$assets/qq-pc-worker.target" /etc/systemd/system/qq-pc-worker.target
sudo -n systemd-analyze verify \
  /etc/systemd/system/qq-pc-tunnel.service \
  /etc/systemd/system/hapi-runner-qq-pc.service \
  /etc/systemd/system/qq-pc-worker.target
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now qq-pc-worker.target

printf '%s\n' 'skills:'
sudo -n find /home/qqcodex/.codex/skills -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort
printf '%s\n' 'services:'
sudo -n systemctl is-enabled qq-pc-worker.target
sudo -n systemctl is-active qq-pc-tunnel.service
sudo -n systemctl is-active hapi-runner-qq-pc.service
