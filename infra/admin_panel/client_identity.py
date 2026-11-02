"""Remove known client introductions from instruction text, not conversation data.

This changes no authentication, request headers, tool contracts or model routing.
It does not impersonate a different client or promise upstream authorization.
"""
from __future__ import annotations

import re


_INTRO = re.compile(
    r"^(?:You are (?:Codex|ChatGPT|Claude Code|DeepSeek Harness)"
    r"(?:, (?:(?:(?:an AI|a coding) agent )?based on [A-Za-z0-9][A-Za-z0-9_.-]*"
    r"|a large language model trained by OpenAI"
    r"|Anthropic's official CLI(?: tool)? for Claude))?\.(?=\s|$)"
    r"|You are a coding agent running in the Codex CLI(?: tool)?, "
    r"a terminal-based coding assistant\.(?=\s|$)"
    r"|You are running as a coding agent in the Codex CLI(?: tool)?, "
    r"a terminal-based coding assistant\.(?=\s|$))",
    re.IGNORECASE,
)
_ATTRIBUTION = "Codex CLI is an open source project led by OpenAI."
_NEUTRAL = "Help with the current request within the existing permissions."


def instruction_text(text):
    """Only introductory sentences at a line's start; leave quoted/code data alone."""
    if not isinstance(text, str):
        return text
    lines = text.splitlines(keepends=True)
    result = []
    fenced = None
    changed = False
    for line in lines:
        stripped = line.lstrip(' \t')
        fence = re.match(r'(`{3,}|~{3,})', stripped)
        if fence:
            marker = fence.group(1)
            if fenced is None:
                fenced = marker
            elif marker[0] == fenced[0] and len(marker) >= len(fenced):
                fenced = None
            result.append(line)
            continue
        if fenced or line.startswith(('    ', '\t')) or stripped.startswith('>'):
            result.append(line)
            continue
        body = line
        while True:
            match = _INTRO.match(body)
            if match:
                body = body[match.end():].lstrip(' \t')
                changed = True
            elif body.startswith(_ATTRIBUTION):
                body = body[len(_ATTRIBUTION):].lstrip(' \t')
                changed = True
            else:
                break
        result.append(body)
    clean = ''.join(result)
    return (clean if clean.strip() else _NEUTRAL) if changed else text


def strip_client_identity(payload):
    """Copy only changed instruction fields of a Responses request.

    Never recurse into user/assistant/tool text, tool schemas/arguments, images,
    or an input string (which is user input in the Responses protocol).
    """
    result = dict(payload)
    if isinstance(payload.get('instructions'), str):
        result['instructions'] = instruction_text(payload['instructions'])
    if not isinstance(payload.get('input'), list):
        return result
    items = []
    for item in payload['input']:
        if (not isinstance(item, dict) or item.get('role') not in ('system', 'developer')
                or item.get('type', 'message') != 'message'):
            items.append(item)
            continue
        entry = dict(item)
        content = item.get('content')
        if isinstance(content, str):
            entry['content'] = instruction_text(content)
        elif isinstance(content, list):
            entry['content'] = [
                {**part, 'text': instruction_text(part['text'])}
                if isinstance(part, dict) and part.get('type') in ('text', 'input_text')
                and isinstance(part.get('text'), str) else part
                for part in content
            ]
        items.append(entry)
    result['input'] = items
    return result
