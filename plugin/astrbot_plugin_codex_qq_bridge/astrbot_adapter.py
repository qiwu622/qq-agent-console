"""Optional AstrBot boundary. The conversation engine never imports AstrBot."""
import copy
import json
import logging
import sqlite3
from pathlib import Path

from astrbot.api.event import MessageChain as AstrChain
import astrbot.api.message_components as A

from . import messages as M

# Preserve the existing plugin's compatibility with AstrBot File.file_ versions.
# This patch lives only in the optional AstrBot adapter.
try:
    _probe = A.File(name='probe', url='probe')
    _probe.file = 'probe'
except Exception:
    _file_setattr = A.File.__setattr__

    def _set_file(self, name, value):
        _file_setattr(self, 'file_' if name == 'file' else name, value)

    A.File.__setattr__ = _set_file


def to_astrbot(chain):
    parts = []
    for part in chain.chain:
        if isinstance(part, M.Plain): parts.append(A.Plain(part.text))
        elif isinstance(part, M.At): parts.append(A.At(qq=part.qq))
        elif isinstance(part, M.Reply): parts.append(A.Reply(id=part.id))
        elif isinstance(part, M.Image):
            if part.url: parts.append(A.Image.fromURL(part.url))
            else: parts.extend(AstrChain().file_image(part.file).chain)
        elif isinstance(part, M.File):
            item = A.File(file=part.file, name=part.name, url=part.url or part.file)
            if hasattr(item, 'file_'): item.file_ = part.file
            parts.append(item)
        else: raise TypeError('Unsupported outbound message component')
    return AstrChain(parts)


class AstrBotEvent:
    def __init__(self, event):
        self.raw_event = event
        if hasattr(event, 'bot'): self.bot = event.bot
        self.message_obj = copy.copy(event.message_obj)
        self.message_obj.message = [
            M.At(str(p.qq)) if isinstance(p, A.At) else
            M.Reply(str(p.id)) if isinstance(p, A.Reply) else p
            for p in event.get_messages() or []
        ]

    def __getattr__(self, name): return getattr(object.__getattribute__(self, 'raw_event'), name)
    def get_messages(self): return self.message_obj.message

    async def send(self, chain):
        event = copy.copy(self.raw_event)
        if hasattr(self, 'bot'): event.bot = self.bot
        return await event.send(chain if isinstance(chain, AstrChain) else to_astrbot(chain))


class AstrBotPlatform:
    def __init__(self, platform): self.platform = platform
    def __getattr__(self, name): return getattr(object.__getattribute__(self, 'platform'), name)
    def create_event(self, message): return AstrBotEvent(self.platform.create_event(message))


class AstrBotContext:
    def __init__(self, context): self.raw_context = context
    def __getattr__(self, name): return getattr(object.__getattribute__(self, 'raw_context'), name)

    def get_platform_inst(self, platform_id):
        platform = self.raw_context.get_platform_inst(platform_id)
        return AstrBotPlatform(platform) if platform else None

    async def send_message(self, umo, chain):
        return await self.raw_context.send_message(umo, to_astrbot(chain))

    def load_persona(self, fallback):
        try:
            config = json.loads(Path('/AstrBot/data/cmd_config.json').read_text(encoding='utf-8-sig'))
            persona_id = (config.get('provider_settings') or {}).get('default_personality')
            if not persona_id: return fallback
            with sqlite3.connect('/AstrBot/data/data_v4.db') as db:
                row = db.execute('SELECT system_prompt FROM personas WHERE persona_id=? LIMIT 1', (persona_id,)).fetchone()
            return str(row[0]).strip() if row and row[0] else fallback
        except Exception:
            logging.getLogger('qq-agent').warning('Could not load AstrBot persona')
            return fallback
