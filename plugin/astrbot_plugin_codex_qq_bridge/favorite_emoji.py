from __future__ import annotations

import asyncio
import hashlib
import json
import os
import posixpath
import shutil
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit


TOOL_NAME = "qq_save_favorite_emoji"
LIST_TOOL = "qq_list_favorite_emojis"
PREVIEW_TOOL = "qq_preview_favorite_emoji"
ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


class QQFavoriteEmojiService:
    """Safely copy one HAPI workspace image into the bot QQ favorite faces."""

    def __init__(
        self,
        *,
        run_resolver: Callable[[str], dict[str, Any] | None],
        outbox_dir: str | Path,
        outbox_host_dir: str | Path,
        download_file: Callable[[Any, str, str], Awaitable[tuple[str, str, bool]]],
        get_file_size: Callable[[Any, str, str], Awaitable[int]],
        onebot_caller: Callable[..., Awaitable[Any]] | None = None,
        max_bytes: int = 10 * 1024 * 1024,
        verification_attempts: int = 5,
        verification_delay: float = 1.0,
    ):
        self.run_resolver = run_resolver
        self.outbox_dir = Path(outbox_dir)
        self.outbox_host_dir = PurePosixPath(str(outbox_host_dir).replace("\\", "/"))
        self.download_file = download_file
        self.get_file_size = get_file_size
        self.onebot_caller = onebot_caller
        self.max_bytes = min(max(1, int(max_bytes)), 10 * 1024 * 1024)
        self.verification_attempts = max(1, int(verification_attempts))
        self.verification_delay = max(0.0, float(verification_delay))

    def list_tools(self, umo: str) -> list[dict[str, Any]]:
        if self.run_resolver(umo) is None:
            return []
        return [
            {
                "name": TOOL_NAME,
                "description": (
                    "把当前 Codex/HAPI 工作区内的一张图片直接加入机器人 QQ 的收藏表情。"
                    "仅在用户明确要求收藏、保存或上传表情包时调用；普通照片和隐私截图不要收藏。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "当前 HAPI 工作区内图片的绝对路径",
                        }
                    },
                    "required": ["path"],
                    "additionalProperties": False,
                },
            },
            {"name": LIST_TOOL, "description": "分页读取机器人 QQ 已有收藏表情，返回可用于预览和回复的 emoji_id；不收藏新图片。",
             "parameters": {"type": "object", "properties": {
                 "offset": {"type": "integer", "minimum": 0, "maximum": 999},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 12}}, "additionalProperties": False}},
            {"name": PREVIEW_TOOL, "description": "预览一张已有收藏表情；返回图片附件，读取视觉内容后再判断是否适合当前对话。",
             "parameters": {"type": "object", "properties": {"emoji_id": {"type": "string"}},
                            "required": ["emoji_id"], "additionalProperties": False}},
        ]

    async def call_tool(self, umo: str, name: str, arguments: dict[str, Any]) -> dict:
        if name == LIST_TOOL:
            offset, limit = arguments.get('offset', 0), arguments.get('limit', 6)
            if type(offset) is not int or type(limit) is not int or not 0 <= offset <= 999 or not 1 <= limit <= 12:
                raise ValueError('表情列表分页参数无效')
            entries = await self._favorites(umo)
            return {'text': json.dumps({'total': len(entries), 'items': entries[offset:offset+limit],
                    'next_offset': offset+limit if offset+limit < len(entries) else None}, ensure_ascii=False), 'image_urls': []}
        if name == PREVIEW_TOOL:
            url = await self.emoji_url(umo, str(arguments.get('emoji_id') or ''))
            return {'text': '这是所选收藏表情的预览，请读取图片附件后判断语境；预览不会向 QQ 发送图片。', 'image_urls': [url]}
        if name != TOOL_NAME:
            raise KeyError(f"favorite emoji tool is unavailable: {name}")
        run = self.run_resolver(umo)
        if run is None:
            raise RuntimeError("the QQ turn or HAPI session is no longer active")
        path = self._validate_path(str(arguments.get("path") or ""), str(run.get("workspace") or ""))
        client = run.get("client")
        sid = str(run.get("session_id") or "")
        event = run.get("event")
        bot = getattr(event, "bot", None)
        if client is None or not sid or bot is None:
            raise RuntimeError("the active QQ/HAPI run context is incomplete")

        remote_size = int(await self.get_file_size(client, sid, path) or 0)
        if remote_size > self.max_bytes:
            raise ValueError("favorite emoji exceeds the 10 MiB size limit")

        tmp_path: str | None = None
        shared_path: Path | None = None
        try:
            tmp_path, filename, detected_image = await self.download_file(client, sid, path)
            actual_size = os.path.getsize(tmp_path)
            if actual_size <= 0 or actual_size > self.max_bytes:
                raise ValueError("favorite emoji is empty or exceeds the 10 MiB size limit")
            if not detected_image or not self._has_image_signature(tmp_path):
                raise ValueError("favorite emoji is not a supported image")

            md5 = await asyncio.to_thread(self._md5_file, tmp_path)
            suffix = Path(filename).suffix.lower() or Path(path).suffix.lower()
            shared_name = f"favorite-{uuid.uuid4().hex}{suffix}"
            shared_path = self.outbox_dir / shared_name
            await asyncio.to_thread(shutil.copyfile, tmp_path, shared_path)
            await asyncio.to_thread(os.chmod, shared_path, 0o600)
            host_path = self.outbox_host_dir / shared_name

            call_onebot = self.onebot_caller or self._load_onebot_caller()
            await call_onebot(
                bot,
                "add_custom_face",
                file=str(host_path),
                emoji_id="",
                package_id=0,
                file_name=Path(filename).name,
                file_size=str(actual_size),
                md5=md5,
                is_mark_face=False,
                is_origin=True,
            )

            confirmed = False
            for attempt in range(self.verification_attempts):
                details = await call_onebot(bot, "fetch_custom_face_detail", count=1000)
                if self._contains_md5(details, md5):
                    confirmed = True
                    break
                if attempt + 1 < self.verification_attempts and self.verification_delay:
                    await asyncio.sleep(self.verification_delay)
            if not confirmed:
                raise RuntimeError("QQ did not return the newly saved favorite emoji")

            return {
                "name": TOOL_NAME,
                "text": "已保存到机器人 QQ 的收藏表情，并已回读确认。",
                "image_urls": [],
            }
        finally:
            if shared_path is not None:
                try:
                    shared_path.unlink()
                except OSError:
                    pass
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    async def _favorites(self, umo: str) -> list[dict]:
        run = self.run_resolver(umo)
        if run is None or getattr(run.get('event'), 'bot', None) is None:
            raise RuntimeError('the QQ turn is no longer active')
        caller = self.onebot_caller or self._load_onebot_caller()
        payload = await caller(run['event'].bot, 'fetch_custom_face', count=1000)
        if isinstance(payload, dict):
            payload = payload.get('data')
        if not isinstance(payload, list):
            raise RuntimeError('QQ 收藏表情列表未能确认')
        entries, seen = [], set()
        for url in payload[:1000]:
            if not isinstance(url, str) or url in seen:
                continue
            parsed = urlsplit(url)
            host = (parsed.hostname or '').lower()
            if (parsed.scheme not in ('http', 'https') or parsed.username or parsed.password
                    or not any(host == suffix or host.endswith('.'+suffix) for suffix in ('qq.com', 'qpic.cn', 'gtimg.com'))):
                continue
            seen.add(url)
            entries.append({'emoji_id': hashlib.sha256(url.encode()).hexdigest()[:24], 'url': url})
        return entries

    async def emoji_url(self, umo: str, emoji_id: str) -> str:
        if len(emoji_id) != 24 or any(c not in '0123456789abcdef' for c in emoji_id):
            raise ValueError('请使用收藏列表返回的 emoji_id')
        for entry in await self._favorites(umo):
            if entry['emoji_id'] == emoji_id:
                return entry['url']
        raise ValueError('该表情已不在当前 QQ 收藏中，请重新选择')

    @staticmethod
    def _validate_path(path: str, workspace: str) -> str:
        if not path or "\x00" in path or not path.startswith("/"):
            raise ValueError("favorite emoji path must be an absolute HAPI workspace path")
        normalized = posixpath.normpath(path)
        root = posixpath.normpath(workspace)
        if not root.startswith("/"):
            raise RuntimeError("the active HAPI workspace is invalid")
        try:
            within_workspace = posixpath.commonpath([root, normalized]) == root
        except ValueError:
            within_workspace = False
        if not within_workspace or normalized == root:
            raise ValueError("favorite emoji path is outside the active HAPI workspace")
        if posixpath.splitext(normalized)[1].lower() not in ALLOWED_EXTENSIONS:
            raise ValueError("favorite emoji must be PNG, JPEG, GIF, WebP, or BMP")
        return normalized

    @staticmethod
    def _has_image_signature(path: str) -> bool:
        with open(path, "rb") as handle:
            head = handle.read(16)
        return (
            head.startswith(b"\x89PNG\r\n\x1a\n")
            or head.startswith(b"\xff\xd8\xff")
            or head.startswith((b"GIF87a", b"GIF89a"))
            or (head.startswith(b"RIFF") and head[8:12] == b"WEBP")
            or head.startswith(b"BM")
        )

    @staticmethod
    def _md5_file(path: str) -> str:
        digest = hashlib.md5()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(64 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _contains_md5(payload: Any, expected: str) -> bool:
        items = payload
        if isinstance(payload, dict):
            items = payload.get("emojiInfoList", payload.get("data", []))
        if not isinstance(items, list):
            return False
        target = expected.lower()
        return any(
            isinstance(item, dict) and str(item.get("md5") or "").lower() == target
            for item in items
        )

    @staticmethod
    def _load_onebot_caller():
        try:
            from astrbot_plugin_qq_tools.utils import call_onebot
        except ImportError:
            from data.plugins.astrbot_plugin_qq_tools.utils import call_onebot
        return call_onebot
