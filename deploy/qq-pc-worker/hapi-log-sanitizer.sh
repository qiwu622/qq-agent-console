#!/usr/bin/env bash
set -Eeuo pipefail

logs_dir="${1:-}"
case "${logs_dir}" in
    /home/yangding/.hapi/logs|/home/qqcodex/.hapi/logs)
        ;;
    *)
        echo "Unsupported HAPI log directory" >&2
        exit 2
        ;;
esac

[[ -d "${logs_dir}" ]] || exit 0
for log_file in "${logs_dir}"/*.log; do
    [[ -f "${log_file}" ]] || continue
    /usr/bin/sed -Ei \
        -e 's/(Bearer[[:space:]]+)[A-Za-z0-9+\/_~.=-]{16,}/\1[REDACTED]/g' \
        "${log_file}"
done

if /usr/bin/grep -RIlE 'Bearer[[:space:]]+[A-Za-z0-9+\/_~.=-]{16,}' "${logs_dir}" >/dev/null; then
    echo "Unsanitized HAPI bearer credential remains" >&2
    exit 1
fi
