from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import jsonschema


MODEL_VALUES = ["gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"]
EFFORT_VALUES = ["low", "medium", "high", "xhigh", "max", "ultra"]
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
MAX_BRIDGE_RESPONSE_BYTES = 12 * 1024 * 1024
SECRET_RE = re.compile(
    r"(?i)(authorization|bearer|token|secret|password|passwd|api[_-]?key)"
    r"(\s*[:=]?\s*)([^\s,;]+)"
)


def _safe_error(value: object, limit: int = 700) -> str:
    text = str(value or "desktop bridge error").replace("\x00", "")
    text = SECRET_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}[hidden]", text)
    return re.sub(r"\s+", " ", text).strip()[:limit] or "desktop bridge error"


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


DESKTOP_CODEX_TOOLS = {
    "desktop_take_screenshot": {
        "description": (
            "Capture all monitors in the currently signed-in Windows desktop and send the image "
            "directly to the current administrator QQ private chat. This is read-only and does "
            "not control the mouse or keyboard. Call only when the administrator asks to see "
            "the computer screen."
        ),
        "parameters": _schema({}),
        "action": "capture_screenshot",
        "argument_map": {},
    },
    "desktop_codex_list_threads": {
        "description": (
            "列出 Windows Codex 桌面端已有任务。电脑项目必须先查这里；旧任务存在时应继续旧任务，"
            "不要创建 pc-admin HAPI 会话。用 active=true 判断正在运行；active=null 或 phase=unknown"
            "表示无法确认实时状态，历史 notLoaded/interrupted 不代表已停止，不能据此回答没有运行任务。"
        ),
        "parameters": _schema(
            {
                "query": {"type": "string", "description": "可选的项目名、标题或目录关键词"},
                "project_path": {"type": "string", "description": "可选的 Windows 绝对项目目录"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            }
        ),
        "action": "list_threads",
        "argument_map": {"project_path": "cwd"},
    },
    "desktop_codex_search_projects": {
        "description": (
            "在 Windows 本机查找真实项目目录，并返回与目录关联的旧 Codex 桌面任务。"
            "当项目别名与目录名不同（如仙渊/xiany）时使用。只读搜索，不执行命令。"
        ),
        "parameters": _schema(
            {
                "query": {"type": "string", "minLength": 2, "description": "项目名或关键词"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
            },
            ["query"],
        ),
        "action": "search_projects",
        "argument_map": {},
    },
    "desktop_codex_open_thread": {
        "description": "把 Windows Codex 桌面端切换到指定旧任务并显示在屏幕上，不发送消息。",
        "parameters": _schema(
            {"thread_id": {"type": "string", "format": "uuid", "description": "桌面任务 UUID"}},
            ["thread_id"],
        ),
        "action": "open_thread",
        "argument_map": {},
    },
    "desktop_codex_send_message": {
        "description": (
            "向已有 Windows Codex 桌面任务发送消息并默认切到该任务。任务正在运行时会把消息"
            "追加到当前 turn；空闲时会开始新 turn，并自动把进度、审批和最终结果推送到当前管理员私聊。"
            "继续老项目时使用此工具；未要求换模型时省略 model 和 reasoning_effort，保留任务当前设置。"
            "这不需要 pc-admin HAPI 上线。"
        ),
        "parameters": _schema(
            {
                "thread_id": {"type": "string", "format": "uuid"},
                "message": {"type": "string", "minLength": 1, "maxLength": 120000},
                "model": {"type": "string", "enum": MODEL_VALUES},
                "reasoning_effort": {"type": "string", "enum": EFFORT_VALUES},
                "open_window": {"type": "boolean", "default": True},
            },
            ["thread_id", "message"],
        ),
        "action": "send_message",
        "argument_map": {},
    },
    "desktop_codex_create_thread": {
        "description": (
            "仅在管理员明确说“新对话/新任务”时，在已确认的真实 Windows 项目目录创建新桌面任务。"
            "不得因为没找到旧任务就擅自调用。"
        ),
        "parameters": _schema(
            {
                "project_path": {"type": "string", "description": "现有 Windows 绝对目录，如 D:\\Projects\\app"},
                "message": {"type": "string", "maxLength": 120000},
                "model": {"type": "string", "enum": MODEL_VALUES, "default": "gpt-5.6-sol"},
                "reasoning_effort": {"type": "string", "enum": EFFORT_VALUES, "default": "max"},
                "open_window": {"type": "boolean", "default": True},
            },
            ["project_path"],
        ),
        "action": "create_thread",
        "argument_map": {},
    },
    "desktop_codex_watch_thread": {
        "description": (
            "读取指定 Windows Codex 桌面任务的当前 turn 状态，并让后台持续监控。"
            "任务出现新进度、审批请求或结束时会主动推送到当前管理员私聊。"
        ),
        "parameters": _schema(
            {"thread_id": {"type": "string", "format": "uuid", "description": "桌面任务 UUID"}},
            ["thread_id"],
        ),
        "action": "thread_status",
        "argument_map": {},
    },
    "desktop_codex_archive_thread": {
        "description": "关闭指定桌面任务：只归档，不删除任务、项目或对话数据。",
        "parameters": _schema(
            {"thread_id": {"type": "string", "format": "uuid", "description": "桌面任务 UUID"}},
            ["thread_id"],
        ),
        "action": "archive_thread",
        "argument_map": {},
    },
}


class DesktopCodexTools:
    def __init__(self, endpoint: str, token: str, timeout: int = 45):
        parsed = urllib.parse.urlsplit(str(endpoint or "").rstrip("/"))
        if parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("desktop Codex endpoint must be an http URL without credentials")
        self.endpoint = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "")
        ).rstrip("/")
        self.token = str(token or "")
        self.timeout = max(5, min(int(timeout), 120))

    @property
    def enabled(self) -> bool:
        return bool(self.endpoint and len(self.token) >= 32)

    def list_tools(self) -> list[dict]:
        if not self.enabled:
            return []
        return [
            {
                "name": name,
                "description": spec["description"],
                "parameters": spec["parameters"],
            }
            for name, spec in DESKTOP_CODEX_TOOLS.items()
        ]

    async def call_tool(self, name: str, arguments: dict) -> dict:
        if not self.enabled:
            raise RuntimeError("desktop Codex bridge is not configured")
        spec = DESKTOP_CODEX_TOOLS.get(str(name or ""))
        if spec is None:
            raise KeyError(f"desktop Codex tool is unavailable: {name}")
        if not isinstance(arguments, dict):
            raise ValueError("tool arguments must be a JSON object")
        try:
            jsonschema.validate(instance=arguments, schema=spec["parameters"])
        except jsonschema.ValidationError as exc:
            raise ValueError(f"invalid arguments: {exc.message}") from exc
        payload: dict[str, Any] = {"action": spec["action"]}
        argument_map = spec.get("argument_map") or {}
        for key, value in arguments.items():
            payload[argument_map.get(key, key)] = value
        if spec["action"] == "create_thread":
            payload.setdefault("model", "gpt-5.6-sol")
            payload.setdefault("reasoning_effort", "max")
        result = await asyncio.to_thread(self._request, payload)
        if spec["action"] == "capture_screenshot":
            return self._screenshot_result(name, result)
        return {
            "name": name,
            "text": json.dumps(result, ensure_ascii=False, separators=(",", ":")),
            "image_urls": [],
        }

    async def list_pending_approvals(self, thread_id: str) -> list[dict]:
        if not self.enabled:
            return []
        result = await asyncio.to_thread(
            self._request,
            {"action": "list_approvals", "thread_id": str(thread_id or "")},
        )
        approvals = result.get("approvals")
        return [item for item in approvals if isinstance(item, dict)] if isinstance(approvals, list) else []

    async def respond_approval(self, approval_id: str, decision: str) -> dict:
        if not self.enabled:
            raise RuntimeError("desktop Codex bridge is not configured")
        return await asyncio.to_thread(
            self._request,
            {
                "action": "respond_approval",
                "approval_id": str(approval_id or ""),
                "decision": str(decision or ""),
            },
        )

    async def thread_status(self, thread_id: str) -> dict:
        if not self.enabled:
            raise RuntimeError("desktop Codex bridge is not configured")
        result = await asyncio.to_thread(
            self._request,
            {"action": "thread_status", "thread_id": str(thread_id or "")},
        )
        if any(key in result for key in ("active", "phase", "turn_id", "latest_turn")):
            return result
        status = result.get("status")
        return status if isinstance(status, dict) else result

    async def monitor_keep_awake(self, lease_id: str, active: bool) -> dict:
        """Internal monitor lifecycle action; never exposed to group model tools."""
        if not self.enabled:
            raise RuntimeError('desktop Codex bridge is not configured')
        return await asyncio.to_thread(self._request, {
            'action':'monitor_keep_awake', 'lease_id':lease_id, 'active':active, 'ttl_seconds':180,
        })

    async def resume_network_turn(self, thread_id, expected_turn_id, request_id):
        """Internal opt-in recovery. Windows verifies the same failed turn again."""
        if not self.enabled:
            raise RuntimeError('desktop Codex bridge is not configured')
        return await asyncio.to_thread(self._request, {
            'action':'resume_network_turn', 'thread_id':thread_id,
            'expected_turn_id':expected_turn_id, 'request_id':request_id,
        })

    @staticmethod
    def _screenshot_result(name: str, result: dict) -> dict:
        encoded = result.get("image_base64")
        if not isinstance(encoded, str) or not encoded:
            raise RuntimeError("desktop bridge did not return a screenshot")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise RuntimeError("desktop bridge returned invalid screenshot data") from exc
        if not raw.startswith(b"\xff\xd8\xff"):
            raise RuntimeError("desktop bridge returned a non-JPEG screenshot")
        if not raw or len(raw) > MAX_SCREENSHOT_BYTES:
            raise RuntimeError("desktop screenshot exceeds the size limit")
        public = {
            "captured": bool(result.get("captured")),
            "mime_type": "image/jpeg",
            "dimensions": str(result.get("dimensions") or "unknown")[:32],
            "size": len(raw),
            "captured_at": result.get("captured_at"),
        }
        return {
            "name": name,
            "text": json.dumps(public, ensure_ascii=False, separators=(",", ":")),
            "image_urls": [],
            "_image_bytes": raw,
        }

    def _request(self, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self.endpoint}/v1/action",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_BRIDGE_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raw = exc.read(128 * 1024)
            try:
                detail = json.loads(raw.decode("utf-8")).get("error")
            except Exception:
                detail = f"HTTP {exc.code}"
            raise RuntimeError(_safe_error(detail)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(_safe_error(exc)) from exc
        if len(raw) > MAX_BRIDGE_RESPONSE_BYTES:
            raise RuntimeError("desktop Codex bridge response is too large")
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("desktop Codex bridge returned invalid JSON") from exc
        if not isinstance(decoded, dict) or not decoded.get("ok"):
            raise RuntimeError(_safe_error((decoded or {}).get("error") if isinstance(decoded, dict) else "bridge error"))
        result = decoded.get("result")
        return result if isinstance(result, dict) else {}
