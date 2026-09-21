"""Bounded FIFO admission; one active turn owns a window and its QQ tools."""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field


class QueueRejected(Exception):
    pass


@dataclass
class Window:
    tickets: list[Ticket] = field(default_factory=list)
    senders: dict[str, int] = field(default_factory=dict)
    count: int = 0


@dataclass
class Ticket:
    umo: str
    sender: str
    window: Window
    position: int
    deadline: float
    limited: bool
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    acquired: bool = False
    released: bool = False


class TurnQueue:
    def __init__(self, config):
        self.window_limit = max(1, min(int(config.get('queue_window_limit', 9)), 32))
        self.sender_limit = max(1, min(int(config.get('queue_sender_limit', 2)), self.window_limit))
        self.total_limit = max(1, min(int(config.get('queue_total_limit', 32)), 128))
        self.wait_timeout = max(1, min(float(config.get('queue_wait_timeout', 120)), 600))
        self.windows: dict[str, Window] = {}
        self.failures: OrderedDict[str, tuple[int, float]] = OrderedDict()
        self.total = 0
        self.closed = False

    def _check_cooldown(self, umo):
        failures, until = self.failures.get(umo, (0, 0))
        if until > time.monotonic():
            raise QueueRejected('模型服务连续失败，当前窗口暂停接收任务 60 秒，请稍后重新发送。')
        if until:
            self.failures.pop(umo, None)

    def reserve(self, umo: str, sender: str, *, group: bool, limited: bool = True) -> Ticket:
        if self.closed:
            raise QueueRejected('机器人正在重启，请稍后重新发送。')
        if limited:
            self._check_cooldown(umo)
        window = self.windows.get(umo) or Window()
        if group and window.senders.get(sender, 0) >= self.sender_limit:
            raise QueueRejected(f'你已有 {self.sender_limit} 条请求在处理或排队，请等回复后再发送。')
        if window.count >= self.window_limit or (limited and self.total >= self.total_limit):
            raise QueueRejected('当前请求队列已满，这条消息未接单，请稍后重新发送。')
        ticket = Ticket(umo, sender, window, window.count, time.monotonic() + self.wait_timeout, limited)
        self.windows[umo] = window
        window.tickets.append(ticket)
        if len(window.tickets) == 1:
            ticket.ready.set()
        window.count += 1
        window.senders[sender] = window.senders.get(sender, 0) + 1
        if limited:
            self.total += 1
        return ticket

    async def wait(self, ticket: Ticket):
        try:
            await asyncio.wait_for(ticket.ready.wait(), max(0, ticket.deadline - time.monotonic()))
        except TimeoutError as exc:
            raise QueueRejected('排队等待超时，这条消息未执行，请稍后重新发送。') from exc
        ticket.acquired = True
        if self.closed:
            raise QueueRejected('机器人正在重启，请稍后重新发送。')
        if ticket.limited:
            self._check_cooldown(ticket.umo)

    def release(self, ticket: Ticket):
        if ticket.released:
            return
        ticket.released = True
        window = ticket.window
        was_head = window.tickets[0] is ticket
        window.tickets.remove(ticket)
        if was_head and window.tickets:
            window.tickets[0].ready.set()
        window.count -= 1
        window.senders[ticket.sender] -= 1
        if not window.senders[ticket.sender]:
            window.senders.pop(ticket.sender)
        if ticket.limited:
            self.total -= 1
        if not window.count:
            self.windows.pop(ticket.umo, None)

    def record_result(self, umo: str, success: bool):
        if success:
            self.failures.pop(umo, None)
            return
        count, _ = self.failures.pop(umo, (0, 0))
        self.failures[umo] = (count + 1, time.monotonic() + 60 if count + 1 >= 2 else 0)
        while len(self.failures) > 1024:
            self.failures.popitem(last=False)
