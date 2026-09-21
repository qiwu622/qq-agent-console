#!/bin/sh
set -eu

STAMP="$(date +%Y%m%d-%H%M%S)"

if ! id qqcodex >/dev/null 2>&1; then
    useradd --create-home --shell /usr/sbin/nologin qqcodex
fi

install -d -m 0700 -o qqcodex -g qqcodex /srv/qqcodex /srv/qqcodex/chats
install -d -m 0755 -o root -g root /srv/qqcodex/bin
install -d -m 0700 -o qqcodex -g qqcodex /home/qqcodex/.hapi /home/qqcodex/.codex
install -d -m 0750 -o root -g qqcodex /etc/codex-qq-bridge
install -d -m 0700 -o root -g root /root/codex-qq-workspace

if [ ! -s /etc/codex-qq-bridge/workspace-broker.token ]; then
    umask 0077
    head -c 48 /dev/urandom | base64 > /etc/codex-qq-bridge/workspace-broker.token
fi
chown root:qqcodex /etc/codex-qq-bridge/workspace-broker.token
chmod 0640 /etc/codex-qq-bridge/workspace-broker.token

install -m 0755 -o root -g root /tmp/codex-qq-deploy/workspace_broker.py /srv/qqcodex/bin/workspace_broker.py
install -d -m 0755 -o root -g root /usr/local/libexec/qq-codex
install -m 0755 -o root -g root /tmp/codex-qq-deploy/qq-context /usr/local/libexec/qq-codex/qq-context
ln -sfn /usr/local/libexec/qq-codex/qq-context /usr/local/bin/qq-context
ln -sfn /usr/local/libexec/qq-codex/qq-context /srv/qqcodex/bin/qq-context

install -m 0600 -o qqcodex -g qqcodex /root/.codex/auth.json /home/qqcodex/.codex/auth.json
install -m 0600 -o qqcodex -g qqcodex /root/.codex/config.toml /home/qqcodex/.codex/config.toml
sed -i '1i approval_policy = "never"\nsandbox_mode = "workspace-write"' /home/qqcodex/.codex/config.toml
sed -i '/^\[model_providers\.custom\]/i [sandbox_workspace_write]\nnetwork_access = true\n' /home/qqcodex/.codex/config.toml

install -d -m 0700 -o qqcodex -g qqcodex /home/qqcodex/.codex/skills
if [ -d /root/.codex/skills/relay-imagegen ]; then
    cp -a /root/.codex/skills/relay-imagegen /home/qqcodex/.codex/skills/
    chown -R qqcodex:qqcodex /home/qqcodex/.codex/skills/relay-imagegen
fi

if [ ! -s /etc/codex-qq-bridge/public-hapi.env ]; then
    umask 0077
    printf 'CLI_API_TOKEN=' > /etc/codex-qq-bridge/public-hapi.env
    head -c 48 /dev/urandom | base64 | tr -d '\n' >> /etc/codex-qq-bridge/public-hapi.env
    printf '\n' >> /etc/codex-qq-bridge/public-hapi.env
fi
chown root:qqcodex /etc/codex-qq-bridge/public-hapi.env
chmod 0640 /etc/codex-qq-bridge/public-hapi.env

for unit in hapi-runner.service hapi-hub-public.service hapi-runner-public.service codex-qq-workspace-broker.service; do
    if [ -f "/etc/systemd/system/$unit" ]; then
        cp -a "/etc/systemd/system/$unit" "/etc/systemd/system/$unit.backup-$STAMP"
    fi
    install -m 0644 -o root -g root "/tmp/codex-qq-deploy/$unit" "/etc/systemd/system/$unit"
done

systemctl daemon-reload
systemctl enable codex-qq-workspace-broker.service hapi-hub-public.service hapi-runner-public.service hapi-runner.service
systemctl restart codex-qq-workspace-broker.service
systemctl restart hapi-runner.service
systemctl restart hapi-hub-public.service
systemctl restart hapi-runner-public.service
