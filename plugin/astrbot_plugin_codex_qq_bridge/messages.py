"""Transport-neutral messages used by the conversation engine and adapters."""
from dataclasses import dataclass
from typing import Protocol, Any


@dataclass
class Plain:
    text: str


@dataclass
class At:
    qq: str


@dataclass
class Reply:
    id: str


@dataclass
class Image:
    file: str = ''
    url: str = ''

    @classmethod
    def fromURL(cls, url):
        return cls(url=str(url))


@dataclass
class File:
    file: str = ''
    name: str = ''
    url: str = ''


class MessageChain:
    def __init__(self, chain=None):
        self.chain = list(chain or [])

    def message(self, text):
        self.chain.append(Plain(str(text)))
        return self

    def file_image(self, path):
        self.chain.append(Image(file=str(path)))
        return self


class MessageEvent(Protocol):
    unified_msg_origin: str
    message_str: str
    message_obj: Any

    def get_sender_id(self) -> str: ...
    def get_sender_name(self) -> str: ...
    def get_group_id(self) -> str: ...
    def get_self_id(self) -> str: ...
    def get_messages(self) -> list: ...
    def stop_event(self) -> None: ...
    async def send(self, chain: MessageChain): ...
