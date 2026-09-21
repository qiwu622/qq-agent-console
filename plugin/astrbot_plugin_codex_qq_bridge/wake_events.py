from __future__ import annotations

import re


def is_system_wake_event(event) -> bool:
    """Accept only bridge-generated wake events, not AstrBot's generic wake flag."""
    if not bool(getattr(event, "is_wake", False)):
        return False
    text = str(getattr(event, "message_str", "") or "").lstrip()
    return text.startswith("[系统唤醒]")


def should_accept_sender(sender_id: str, self_id: str, event) -> bool:
    if not sender_id:
        return False
    return sender_id != self_id or is_system_wake_event(event)


def should_process_group_event(mentioned: bool, event) -> bool:
    return bool(mentioned or is_system_wake_event(event))


def direct_reminder_message(text: str) -> str | None:
    """Build an immediate reply for reminder wakes; leave other wakes to Codex."""
    value = (text or "").strip()
    if not value.startswith("[系统唤醒]"):
        return None
    remark = value[len("[系统唤醒]") :].strip()
    remark = re.sub(r"^备注\s*[:：]\s*", "", remark)
    match = re.fullmatch(
        r"[\d零一二三四五六七八九十两半点分秒钟小时天今明后早晚上下午中凌晨周星期:：\s]*"
        r"提醒(?:用户|我)?\s*[:：]?\s*(.+)", remark, re.S,
    )
    if not match:
        return None
    content = match.group(1).strip()
    if not content:
        return None
    return f"提醒你：{content}"
