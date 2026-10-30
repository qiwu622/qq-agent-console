from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from typing import Any

import jsonschema

from .messages import MessageChain


QQ_TOOLS_MODULE = "astrbot_plugin_qq_tools"
HAPI_TOOLS_MODULE = "astrbot_plugin_hapi_connector"
MAX_DESKTOP_SCREENSHOT_BYTES = 8 * 1024 * 1024


class AstrBotQQToolBridge:
    """Expose active QQTools FunctionTools to the current scoped QQ turn."""

    def __init__(
        self,
        context,
        event_resolver: Callable[[str], Any | None],
        admin_qq: str = "",
        hapi_authorizer: Callable[[Any], bool] | None = None,
        desktop_tools: Any | None = None,
        desktop_authorizer: Callable[[Any], bool] | None = None,
        favorite_emoji_service: Any | None = None,
    ):
        self.context = context
        self.event_resolver = event_resolver
        self.admin_qq = str(admin_qq or "")
        self.hapi_authorizer = hapi_authorizer
        self.desktop_tools = desktop_tools
        self.desktop_authorizer = desktop_authorizer
        self.favorite_emoji_service = favorite_emoji_service

    def _hapi_allowed(self, event: Any | None) -> bool:
        if event is not None and self.hapi_authorizer is not None:
            return bool(self.hapi_authorizer(event))
        if event is None or not self.admin_qq:
            return False
        sender_getter = getattr(event, "get_sender_id", None)
        group_getter = getattr(event, "get_group_id", None)
        sender_id = str(sender_getter() or "") if callable(sender_getter) else ""
        group_id = str(group_getter() or "") if callable(group_getter) else ""
        return sender_id == self.admin_qq and not group_id

    def _desktop_allowed(self, event: Any | None) -> bool:
        if event is None or self.desktop_tools is None:
            return False
        if self.desktop_authorizer is not None:
            return bool(self.desktop_authorizer(event))
        return self._hapi_allowed(event)

    def _registered_tools(self, *, include_hapi: bool = False) -> dict[str, Any]:
        if not hasattr(self.context, "get_llm_tool_manager"):
            return {}
        manager = self.context.get_llm_tool_manager()
        result = {}
        for tool in manager.func_list:
            modules = (
                str(getattr(tool, "handler_module_path", "") or ""),
                str(getattr(type(tool), "__module__", "") or ""),
                str(getattr(getattr(tool, "handler", None), "__module__", "") or ""),
            )
            is_qq_tool = any(QQ_TOOLS_MODULE in module for module in modules)
            is_hapi_tool = include_hapi and any(HAPI_TOOLS_MODULE in module for module in modules)
            if not is_qq_tool and not is_hapi_tool:
                continue
            if not bool(getattr(tool, "active", True)):
                continue
            result[str(tool.name)] = tool
        return result

    async def list_tools(self, umo: str) -> list[dict]:
        event = self.event_resolver(umo)
        tools = [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters or {
                    "type": "object",
                    "properties": {},
                },
            }
            for tool in sorted(
                self._registered_tools(include_hapi=self._hapi_allowed(event)).values(),
                key=lambda item: item.name,
            )
        ]
        if self._desktop_allowed(event):
            tools.extend(self.desktop_tools.list_tools())
        if self.favorite_emoji_service is not None:
            tools.extend(self.favorite_emoji_service.list_tools(umo))
        return sorted(tools, key=lambda item: str(item.get("name") or ""))

    async def call_tool(self, umo: str, name: str, arguments: dict, *, event_override=None) -> dict:
        event = event_override if event_override is not None else self.event_resolver(umo)
        if event is None or str(getattr(event, "unified_msg_origin", "")) != umo:
            raise RuntimeError("the QQ turn is no longer active")
        if self.favorite_emoji_service is not None:
            favorite_tools = {
                item["name"]: item
                for item in self.favorite_emoji_service.list_tools(umo)
            }
            favorite_tool = favorite_tools.get(name)
            if favorite_tool is not None:
                self._validate_arguments(arguments, favorite_tool.get("parameters"))
                return await self.favorite_emoji_service.call_tool(umo, name, arguments)
        if self._desktop_allowed(event):
            desktop_names = {item["name"] for item in self.desktop_tools.list_tools()}
            if name in desktop_names:
                result = await self.desktop_tools.call_tool(name, arguments)
                screenshot = result.pop("_image_bytes", None)
                if screenshot is not None:
                    await self._send_desktop_screenshot(event, screenshot)
                    result["text"] = "Windows desktop screenshot sent to this administrator chat."
                return result
        tools = self._registered_tools(include_hapi=self._hapi_allowed(event))
        tool = tools.get(name)
        if tool is None:
            raise KeyError(f"QQ tool is unavailable: {name}")
        self._validate_arguments(arguments, tool.parameters)

        # Only the optional AstrBot tool adapter needs these imports.
        from astrbot.core.agent.message import ImageURLPart, Message
        from astrbot.core.astr_agent_context import AgentContextWrapper, AstrAgentContext
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor

        run_context = AgentContextWrapper(
            context=AstrAgentContext(context=getattr(self.context, "raw_context", self.context), event=event),
            messages=[Message(role="user", content=[])],
            tool_call_timeout=120,
        )
        text_parts: list[str] = []
        async for item in FunctionToolExecutor.execute(
            tool,
            run_context,
            **arguments,
        ):
            for content in getattr(item, "content", []) if item is not None else []:
                if getattr(content, "type", "") == "text" and getattr(content, "text", ""):
                    text_parts.append(str(content.text))

        image_urls: list[str] = []
        for message in run_context.messages:
            if not isinstance(message.content, list):
                continue
            for part in message.content:
                if isinstance(part, ImageURLPart):
                    url = str(part.image_url.url or "")
                    if url and url not in image_urls:
                        image_urls.append(url)

        return {
            "name": name,
            "text": "\n".join(text_parts).strip() or "工具执行完成。",
            "image_urls": image_urls,
        }

    @staticmethod
    async def _send_desktop_screenshot(event: Any, raw: object) -> None:
        if not isinstance(raw, bytes) or not raw.startswith(b"\xff\xd8\xff"):
            raise RuntimeError("desktop screenshot is not a JPEG image")
        if not raw or len(raw) > MAX_DESKTOP_SCREENSHOT_BYTES:
            raise RuntimeError("desktop screenshot exceeds the size limit")
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix="qq-desktop-screenshot-",
                suffix=".jpg",
                delete=False,
            ) as handle:
                handle.write(raw)
                temp_path = handle.name

            await event.send(MessageChain().file_image(temp_path))
        finally:
            if temp_path:
                try:
                    os.remove(temp_path)
                except FileNotFoundError:
                    pass

    @staticmethod
    def _validate_arguments(arguments: dict, parameters: dict | None) -> None:
        if not isinstance(arguments, dict):
            raise ValueError("tool arguments must be a JSON object")
        try:
            jsonschema.validate(
                instance=arguments,
                schema=parameters or {"type": "object", "properties": {}},
            )
        except jsonschema.ValidationError as exc:
            raise ValueError(f"invalid arguments: {exc.message}") from exc
