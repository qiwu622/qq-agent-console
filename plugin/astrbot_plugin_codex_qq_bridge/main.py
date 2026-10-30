"""AstrBot plugin entrypoint; standalone mode uses the same engine directly."""
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .engine import QQConversationEngine
from .astrbot_adapter import AstrBotContext, AstrBotEvent


@register('astrbot_plugin_codex_qq_bridge', 'qiwu', 'QQ Agent 对话与执行适配器', '1.0.0')
class CodexQQBridgePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        settings = dict(config)
        settings.setdefault('data_dir', '/AstrBot/data/plugin_data/astrbot_plugin_codex_qq_bridge')
        settings.setdefault('outbox_host_dir', '/root/data/plugin_data/astrbot_plugin_codex_qq_bridge/outbox')
        settings.setdefault('desktop_codex_endpoint', 'http://172.21.0.1:36201')
        alias = Path('/root/data')
        if not alias.exists():
            try: alias.symlink_to('/AstrBot/data', target_is_directory=True)
            except OSError: logger.warning('NapCat shared-data alias is unavailable')
        self.engine = QQConversationEngine(AstrBotContext(context), settings)
        self.engine.context_server.local_roots += (Path('/AstrBot/data').resolve(), Path('/tmp').resolve())

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, 'engine'), name)

    async def initialize(self):
        await self.engine.initialize()

    async def terminate(self):
        await self.engine.terminate()

    @filter.event_message_type(filter.EventMessageType.ALL, priority=50)
    async def bridge_all_messages(self, event: AstrMessageEvent):
        await self.engine.bridge_all_messages(AstrBotEvent(event))
