"""Install the QQ bridge and HAPI notification-suppression patch without restarting AstrBot."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import time


DATA = pathlib.Path("/root/data")
RELEASE = pathlib.Path("/tmp/codex-qq-release")
PLUGIN_NAME = "astrbot_plugin_codex_qq_bridge"
TARGET = DATA / "plugins" / PLUGIN_NAME
CONFIG = DATA / "config" / f"{PLUGIN_NAME}_config.json"
HAPI_TARGET = DATA / "plugins" / "astrbot_plugin_hapi_connector"
STAMP = time.strftime("%Y%m%d-%H%M%S")


def backup(path: pathlib.Path):
    if not path.exists():
        return
    destination = path.with_name(path.name + f".backup-{STAMP}-codex-qq-bridge")
    if path.is_dir():
        shutil.copytree(path, destination)
    else:
        shutil.copy2(path, destination)


def env_secret(path: str, key: str) -> str:
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(f"missing {key}")


backup(TARGET)
backup(CONFIG)
if TARGET.exists():
    shutil.rmtree(TARGET)
shutil.copytree(RELEASE / PLUGIN_NAME, TARGET)

for filename in ("main.py", "notification_manager.py", "file_ops.py", "_conf_schema.json"):
    destination = HAPI_TARGET / filename
    backup(destination)
    shutil.copy2(RELEASE / "hapi_connector_patch" / filename, destination)

admin_config_path = DATA / "config" / "astrbot_plugin_hapi_connector_config.json"
admin_config = json.loads(admin_config_path.read_text(encoding="utf-8"))
public_token = env_secret("/etc/codex-qq-bridge/public-hapi.env", "CLI_API_TOKEN")
broker_token = pathlib.Path("/etc/codex-qq-bridge/workspace-broker.token").read_text().strip()
container_ip = subprocess.check_output(
    ["docker", "inspect", "astrbot", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"],
    text=True,
).strip()

bridge_config = {
    "enabled": True,
    "hapi_endpoint": admin_config["hapi_endpoint"],
    "access_token": admin_config["access_token"],
    "proxy_url": "",
    "public_hapi_endpoint": "http://172.21.0.1:3007",
    "public_access_token": public_token,
    "server_admin_qq": "3498083910",
    "public_machine_name": "qq-public",
    "admin_machine_name": "server-admin",
    "admin_workspace": "/root/codex-qq-workspace/admin-3498083910",
    "workspace_broker_endpoint": "http://172.21.0.1:6191",
    "workspace_broker_token": broker_token,
    "context_listen_host": "0.0.0.0",
    "context_listen_port": 6190,
    "context_public_endpoint": f"http://{container_ip}:6190",
    "recent_message_count": 30,
    "response_timeout": 300,
    "model": "gpt-5.6-sol",
    "reasoning_effort": "max",
    "auto_approve_public": True,
    "max_file_mb": 10,
}
tmp_config = CONFIG.with_suffix(".json.tmp")
tmp_config.write_text(json.dumps(bridge_config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.chmod(tmp_config, 0o600)
tmp_config.replace(CONFIG)

prefix = "/root/codex-qq-workspace/admin-3498083910"
prefixes = list(admin_config.get("suppressed_workspace_prefixes") or [])
if prefix not in prefixes:
    prefixes.append(prefix)
admin_config["suppressed_workspace_prefixes"] = prefixes
tmp_admin = admin_config_path.with_suffix(".json.tmp")
tmp_admin.write_text(json.dumps(admin_config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.chmod(tmp_admin, 0o600)
tmp_admin.replace(admin_config_path)

pathlib.Path("/root/codex-qq-workspace/admin-3498083910").mkdir(parents=True, exist_ok=True)
print(json.dumps({
    "plugin": str(TARGET),
    "config": str(CONFIG),
    "container_ip": container_ip,
    "backup_stamp": STAMP,
}, ensure_ascii=False))
