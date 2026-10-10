#!/bin/sh
# Disable only this standalone proxy and login entry point; preserve credentials
# and account state for a deliberate recovery or subsequent secure removal.
set -eu
test "$(id -u)" = 0
systemctl disable --now codex-egress.service
if [ -f /usr/local/bin/codex-official ]; then
    chmod 000 /usr/local/bin/codex-official
fi
printf '%s\n' 'Official Codex proxy disabled. Existing QQ and original Codex settings were not changed.'
