#!/usr/bin/env bash
set -Eeuo pipefail

readonly target_cidr="8.162.24.147/32"
readonly required_mtu="1400"
readonly check_interval_seconds="10"

if (( $# != 0 )); then
    echo "This service does not accept arguments" >&2
    exit 64
fi

field_after() {
    local line="$1"
    local field="$2"
    local -a parts=()
    local index

    read -r -a parts <<<"${line}"
    for ((index = 0; index < ${#parts[@]}; index++)); do
        if [[ "${parts[index]}" == "${field}" ]]; then
            printf '%s' "${parts[index + 1]:-}"
            return 0
        fi
    done
    return 0
}

reconcile_target_route() {
    local route_line
    local gateway
    local device
    local current_line
    local current_gateway
    local current_device
    local current_mtu

    # A mirrored WSL network also contains the Windows proxy's TUN default.
    # Pin only our server route to the physical uplink, preserving other traffic.
    route_line="$(/usr/sbin/ip -j -4 route show default | /usr/bin/python3 /usr/local/libexec/qq-pc-select-route.py)" || return 1
    gateway="$(field_after "${route_line}" via)"
    device="$(field_after "${route_line}" dev)"

    if [[ -z "${device}" ]]; then
        echo "Unable to determine route device for ${target_cidr}" >&2
        return 1
    fi

    current_line="$(/usr/sbin/ip -4 route show exact "${target_cidr}" | /usr/bin/head -n 1)"
    current_gateway="$(field_after "${current_line}" via)"
    current_device="$(field_after "${current_line}" dev)"
    current_mtu="$(field_after "${current_line}" mtu)"

    if [[ "${current_device}" == "${device}" &&
          "${current_gateway}" == "${gateway}" &&
          "${current_mtu}" == "${required_mtu}" ]]; then
        return 0
    fi

    if [[ -n "${gateway}" ]]; then
        /usr/sbin/ip -4 route replace "${target_cidr}" via "${gateway}" dev "${device}" mtu "${required_mtu}"
    else
        /usr/sbin/ip -4 route replace "${target_cidr}" dev "${device}" mtu "${required_mtu}"
    fi
    echo "Updated the dedicated ${target_cidr} route with MTU ${required_mtu}"
}

until reconcile_target_route; do
    /usr/bin/sleep "${check_interval_seconds}"
done
/usr/bin/systemd-notify --ready

while /usr/bin/sleep "${check_interval_seconds}"; do
    reconcile_target_route || true
done
