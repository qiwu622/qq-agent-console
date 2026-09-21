#!/usr/bin/env bash
set -Eeuo pipefail

ssh_pid=""
cleanup() {
    if [[ -n "${ssh_pid}" ]] && kill -0 "${ssh_pid}" 2>/dev/null; then
        kill "${ssh_pid}" 2>/dev/null || true
        wait "${ssh_pid}" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

start_ssh() {
    /usr/bin/ssh -NT \
        -i /home/yangding/.ssh/qq-pc-worker_ed25519 \
        -o BatchMode=yes \
        -o ExitOnForwardFailure=yes \
        -o StrictHostKeyChecking=yes \
        -o IPQoS=none \
        -o ServerAliveInterval=10 \
        -o ServerAliveCountMax=3 \
        -o ConnectTimeout=30 \
        -o ConnectionAttempts=1 \
        -L 127.0.0.1:33006:172.21.0.1:3006 \
        -L 127.0.0.1:33007:172.21.0.1:3007 \
        -L 127.0.0.1:36190:172.21.0.2:6190 \
        -R 127.0.0.1:36200:127.0.0.1:36200 \
        qqworker@8.162.24.147 &
    ssh_pid=$!
}

public_hub_healthy() {
    /usr/bin/curl \
        --noproxy 127.0.0.1 \
        --fail --silent --show-error \
        --connect-timeout 3 --max-time 5 \
        http://127.0.0.1:33007/health >/dev/null
}

route_signature() {
    /usr/sbin/ip -4 route get 8.162.24.147 | /usr/bin/head -n 1
}

initial_route_signature="$(route_signature)"
notified_ready=false
while true; do
    if [[ "$(route_signature)" != "${initial_route_signature}" ]]; then
        /usr/bin/systemd-notify --status="QQ PC network route changed; restarting tunnel"
        exit 1
    fi
    start_ssh
    connection_ready=false

    for _ in $(seq 1 12); do
        if [[ "$(route_signature)" != "${initial_route_signature}" ]]; then
            /usr/bin/systemd-notify --status="QQ PC network route changed during connect; restarting tunnel"
            exit 1
        fi
        if ! kill -0 "${ssh_pid}" 2>/dev/null; then
            break
        fi
        # SSH creates this listener only after authentication/forward setup.
        # HAPI health is not tunnel health: restarting this shared SSH connection
        # on one slow HTTP probe also tears down desktop monitoring on 36200.
        if /usr/bin/ss -H -ltn 'sport = :33007' | /usr/bin/grep -q .; then
            connection_ready=true
            break
        fi
        sleep 5
    done

    if [[ "${connection_ready}" == true ]]; then
        if [[ "${notified_ready}" == false ]]; then
            /usr/bin/systemd-notify --ready --status="QQ PC tunnels are healthy"
            notified_ready=true
        else
            /usr/bin/systemd-notify --status="QQ PC tunnels reconnected"
        fi

        while kill -0 "${ssh_pid}" 2>/dev/null; do
            sleep 10
            if [[ "$(route_signature)" != "${initial_route_signature}" ]]; then
                /usr/bin/systemd-notify --status="QQ PC network route changed; restarting tunnel"
                exit 1
            fi
            if ! public_hub_healthy; then
                /usr/bin/systemd-notify --status="Public HAPI health delayed; preserving desktop tunnel while SSH keepalive checks transport"
            else
                /usr/bin/systemd-notify --status="QQ PC tunnels are healthy"
            fi
        done
    fi

    /usr/bin/systemd-notify --status="QQ PC tunnel unavailable; reconnecting"
    cleanup
    ssh_pid=""
    sleep 5
done
