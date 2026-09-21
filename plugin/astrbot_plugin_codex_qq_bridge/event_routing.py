from __future__ import annotations

import re

from .wake_events import is_system_wake_event


GROUP_ORIGIN_RE = re.compile(r"(?:^|:)GroupMessage:([^:]+)$", re.IGNORECASE)


def resolve_group_id(event) -> str:
    """Resolve a group ID across AstrBot adapter variants."""
    direct = str(event.get_group_id() or "").strip()
    if direct and direct != "0":
        return direct

    message_obj = getattr(event, "message_obj", None)
    object_value = str(getattr(message_obj, "group_id", "") or "").strip()
    if object_value and object_value != "0":
        return object_value

    origin = str(getattr(event, "unified_msg_origin", "") or "")
    match = GROUP_ORIGIN_RE.search(origin)
    return match.group(1).strip() if match else ""


def should_dispatch(scope: str, *, mentioned: bool, event) -> bool:
    if scope != "group":
        return True
    return bool(mentioned or is_system_wake_event(event))


def _has_slash_command_prefix(event, text: str) -> bool:
    candidates = [text or ""]
    message_obj = getattr(event, "message_obj", None)
    for component in getattr(message_obj, "message", None) or []:
        value = getattr(component, "text", None)
        if isinstance(value, str):
            candidates.append(value)

    raw = getattr(message_obj, "raw_message", None)
    if isinstance(raw, dict):
        for item in raw.get("message", []) or []:
            if item.get("type") == "text":
                value = str((item.get("data") or {}).get("text") or "")
                candidates.append(value)

    return any(value.lstrip().startswith("/") for value in candidates)


def should_block_unmentioned_group(
    scope: str,
    mentioned: bool,
    event,
    text: str,
) -> bool:
    """Stop plain group content from falling through to AstrBot's default LLM."""
    if scope != "group" or mentioned or is_system_wake_event(event):
        return False
    return not _has_slash_command_prefix(event, text)
