import asyncio
import json
import sys

sys.path.insert(0, "/AstrBot/data/plugins")

from astrbot_plugin_hapi_connector import session_ops
from astrbot_plugin_hapi_connector.hapi_client import AsyncHapiClient


async def main():
    with open(
        "/AstrBot/data/config/astrbot_plugin_codex_qq_bridge_config.json",
        encoding="utf-8-sig",
    ) as handle:
        config = json.load(handle)
    client = AsyncHapiClient(
        endpoint=str(config["public_hapi_endpoint"]).rstrip("/"),
        access_token=str(config["public_access_token"]),
        proxy_url=None,
    )
    await client.init()
    try:
        machines = await session_ops.fetch_machines(client)
        safe = []
        for machine in machines:
            metadata = machine.get("metadata") or {}
            safe.append({
                "id": str(machine.get("id") or "")[:8],
                "hostname": machine.get("hostname"),
                "name": machine.get("name"),
                "host": metadata.get("host"),
            })
        print(json.dumps(safe, ensure_ascii=False))
    finally:
        await client.close()


asyncio.run(main())
