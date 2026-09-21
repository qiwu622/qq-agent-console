"""通知推送和去重管理"""

import os
import re
import time
from astrbot.api.event import MessageChain
from astrbot.api import logger
from . import file_ops


class NotificationManager:
    """处理 SSE 事件通知的推送和去重"""

    _IMAGE_MARKER_RE = re.compile(r"\[\[HAPI_IMAGE:([^\]\r\n]+)\]\]")
    _SAFE_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
    _MAX_IMAGES_PER_MESSAGE = 4

    def __init__(self, context, state_mgr, client=None,
                 auto_send_images: bool = False, max_image_mb: int = 10,
                 suppressed_workspace_prefixes: list[str] | None = None):
        self.context = context
        self.state_mgr = state_mgr
        self.client = client
        self.auto_send_images = auto_send_images
        self.max_image_bytes = max(1, min(int(max_image_mb), 10)) * 1024 * 1024
        self.suppressed_workspace_prefixes = tuple(
            str(item).rstrip("/") for item in (suppressed_workspace_prefixes or []) if str(item).strip()
        )
        self._recent_notifications: dict[tuple[str, str, str], float] = {}
        self._event_cache: dict[str, any] = {}

    @classmethod
    def extract_image_markers(cls, text: str) -> tuple[str, list[str]]:
        paths = []
        for match in cls._IMAGE_MARKER_RE.finditer(text):
            path = match.group(1).strip()
            if path and path not in paths and len(paths) < cls._MAX_IMAGES_PER_MESSAGE:
                paths.append(path)
        cleaned = cls._IMAGE_MARKER_RE.sub("", text)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned, paths

    @staticmethod
    def _has_image_signature(path: str) -> bool:
        try:
            with open(path, "rb") as f:
                head = f.read(16)
        except OSError:
            return False
        return (
            head.startswith(b"\x89PNG\r\n\x1a\n")
            or head.startswith(b"\xff\xd8\xff")
            or head.startswith((b"GIF87a", b"GIF89a"))
            or (head.startswith(b"RIFF") and head[8:12] == b"WEBP")
            or head.startswith(b"BM")
        )

    async def _send_chain(self, umo: str, chain: MessageChain) -> bool:
        try:
            await self.context.send_message(umo, chain)
            return True
        except Exception:
            cached_event = self._event_cache.get(umo)
            if cached_event:
                try:
                    await cached_event.send(chain)
                    return True
                except Exception as e:
                    logger.warning("推送到窗口失败 (umo=%s): %s", umo[:20], e)
            return False

    async def _send_marked_image(self, umo: str, session_id: str, path: str):
        ext = os.path.splitext(path)[1].lower()
        if ext not in self._SAFE_IMAGE_EXTS:
            logger.warning("拒绝自动发送非图片扩展名: sid=%s path=%s", session_id[:8], path[:160])
            return

        tmp_path = None
        try:
            size = await file_ops.get_file_size(self.client, session_id, path)
            if size > self.max_image_bytes:
                raise ValueError(f"图片超过 {self.max_image_bytes // 1024 // 1024} MiB 限制")
            tmp_path, _, is_image = await file_ops.download_to_tmp(self.client, session_id, path)
            actual_size = os.path.getsize(tmp_path)
            if not is_image or actual_size > self.max_image_bytes:
                raise ValueError("文件类型或大小不符合自动图片发送限制")
            if not self._has_image_signature(tmp_path):
                raise ValueError("文件内容不是受支持的图片格式")
            await self._send_chain(umo, MessageChain().file_image(tmp_path))
            logger.info("已自动发送 Codex 生成图片: sid=%s path=%s", session_id[:8], path[:160])
        except Exception as e:
            logger.warning("自动发送 Codex 图片失败: sid=%s path=%s error=%s",
                           session_id[:8], path[:160], e)
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    @staticmethod
    def notification_body_key(text: str) -> str:
        """Normalize label variants so duplicate notifications collapse to one body."""
        lines = text.splitlines()
        if len(lines) >= 3 and lines[0].startswith("💬 ") and lines[1].startswith("📂 ") and lines[2].startswith("🤖 "):
            lines = lines[3:]
        elif lines and lines[0].startswith("🏷️ "):
            lines = lines[1:]
        return "\n".join(line.rstrip() for line in lines).strip() or text.strip()

    @staticmethod
    def is_request_notification(text: str) -> bool:
        return "待审批" in text and ("/hapi a" in text or "/hapi answer" in text)

    def should_skip_duplicate(self, umo: str, session_id: str, text: str) -> bool:
        """Drop short-interval duplicate notifications for the same target/session/body."""
        if self.is_request_notification(text):
            return False

        now = time.monotonic()
        dedupe_window = 2.5
        expire_before = now - 30
        for key, ts in list(self._recent_notifications.items()):
            if ts < expire_before:
                self._recent_notifications.pop(key, None)

        body_key = self.notification_body_key(text)
        cache_key = (umo, session_id or "", body_key)
        last_sent = self._recent_notifications.get(cache_key)
        if last_sent is not None and now - last_sent <= dedupe_window:
            logger.info("跳过重复通知: sid=%s umo=%s", (session_id or "global")[:8], umo[:20])
            return True

        self._recent_notifications[cache_key] = now
        return False

    @staticmethod
    def split_message(text: str, max_len: int = 4200) -> list[str]:
        """按行边界将长消息分片"""
        chunks = []
        current = ""
        for line in text.split("\n"):
            if current and len(current) + 1 + len(line) > max_len:
                chunks.append(current)
                current = line
            else:
                current = current + "\n" + line if current else line
        if current:
            chunks.append(current)
        return chunks

    async def push_notification(self, text: str, session_id: str, sessions_cache: list[dict]):
        """推送通知到单个目标窗口，优先走 session 当前路由。"""
        if session_id and self.suppressed_workspace_prefixes:
            session = next((item for item in sessions_cache if item.get("id") == session_id), None)
            workspace = str(((session or {}).get("metadata") or {}).get("path") or "").rstrip("/")
            if workspace and any(
                workspace == prefix or workspace.startswith(prefix + "/")
                for prefix in self.suppressed_workspace_prefixes
            ):
                logger.debug("抑制桥接会话的 HAPI 通知: sid=%s path=%s", session_id[:8], workspace)
                return
        targets = self.state_mgr.select_notification_targets(session_id, sessions_cache)
        clean_text, image_paths = self.extract_image_markers(text)
        if not self.auto_send_images or not self.client or not session_id:
            clean_text, image_paths = text, []

        if targets:
            for umo in targets:
                if self.should_skip_duplicate(umo, session_id, text):
                    continue
                chunks = self.split_message(clean_text) if len(clean_text) > 4200 else ([clean_text] if clean_text else [])

                for chunk in chunks:
                    if not await self._send_chain(umo, MessageChain().message(chunk)):
                        break

                for path in image_paths:
                    await self._send_marked_image(umo, session_id, path)
            return

        if session_id:
            sess = next((s for s in sessions_cache if s["id"] == session_id), None)
            flavor = sess.get("metadata", {}).get("flavor", "unknown") if sess else "unknown"
            logger.error("Session %s [%s] 无绑定窗口且无默认窗口，推送失败", session_id[:8], flavor)
        else:
            logger.error("全局通知无可用默认窗口，推送失败")
