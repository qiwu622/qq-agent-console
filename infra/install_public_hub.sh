#!/bin/sh
set -eu

install -d -m 0750 -o root -g qqcodex /etc/codex-qq-bridge
if [ ! -s /etc/codex-qq-bridge/public-hapi.env ]; then
    umask 0077
    printf 'CLI_API_TOKEN=' > /etc/codex-qq-bridge/public-hapi.env
    head -c 48 /dev/urandom | base64 | tr -d '\n' >> /etc/codex-qq-bridge/public-hapi.env
    printf '\n' >> /etc/codex-qq-bridge/public-hapi.env
fi
chown root:qqcodex /etc/codex-qq-bridge/public-hapi.env
chmod 0640 /etc/codex-qq-bridge/public-hapi.env

install -m 0644 /tmp/codex-qq-deploy/hapi-hub-public.service /etc/systemd/system/hapi-hub-public.service
install -m 0644 /tmp/codex-qq-deploy/hapi-runner-public.service /etc/systemd/system/hapi-runner-public.service
systemctl daemon-reload
systemctl enable hapi-hub-public.service hapi-runner-public.service
systemctl restart hapi-hub-public.service
systemctl restart hapi-runner-public.service
