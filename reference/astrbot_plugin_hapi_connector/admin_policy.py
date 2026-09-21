"""Pure policy helpers for the private administrator HAPI nodes."""

from __future__ import annotations

import posixpath


PC_ADMIN_HOST = "pc-admin"
PC_ADMIN_ROOT = "/mnt"
ADMIN_MACHINE_HOSTS = {PC_ADMIN_HOST, "server-admin"}
ADMIN_CODEX_MODELS = {"gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"}


def admin_machine_host(machine: dict) -> str:
    """Return the guarded administrator host represented by a machine."""
    metadata = machine.get("metadata") or {}
    names = {
        str(metadata.get("host") or "").strip(),
        str(machine.get("hostname") or "").strip(),
        str(machine.get("name") or "").strip(),
    }
    return next((host for host in ADMIN_MACHINE_HOSTS if host in names), "")


def resolve_admin_machine(machines: list[dict], target: str) -> dict | None:
    """Resolve an online admin machine by exact UUID or unique admin host alias."""
    value = str(target or "").strip()
    if not value:
        return None

    exact = next((machine for machine in machines if str(machine.get("id") or "") == value), None)
    if exact is not None:
        return exact
    if value not in ADMIN_MACHINE_HOSTS:
        return None

    matches = [machine for machine in machines if admin_machine_host(machine) == value]
    return matches[0] if len(matches) == 1 else None


def normalise_pc_admin_directory(directory: str) -> tuple[bool, str]:
    """Return a canonical WSL path when it stays under Windows mounts."""
    value = str(directory or "").strip()
    if not value or "\x00" in value or not value.startswith("/"):
        return False, "pc-admin 目录必须是 /mnt 或其下的绝对 WSL 路径"
    canonical = posixpath.normpath(value)
    if canonical == PC_ADMIN_ROOT or canonical.startswith(f"{PC_ADMIN_ROOT}/"):
        return True, canonical
    return False, "pc-admin 只允许访问 /mnt 下的 Windows 挂载盘；Linux 系统目录请使用服务器管理员节点"


def validate_codex_model_effort(model: str, effort: str) -> str | None:
    """Validate administrator model selection without blocking inheritance."""
    if model and model not in ADMIN_CODEX_MODELS:
        return f"Codex model 只允许: {', '.join(sorted(ADMIN_CODEX_MODELS))}"
    if model == "gpt-5.6-luna" and effort == "ultra":
        return "gpt-5.6-luna 不支持 ultra；请选择 max，或改用 gpt-5.6-sol / gpt-5.6-terra"
    return None
