from __future__ import annotations


INLINE_REPLY_LIMIT = 3500
LONG_REPLY_NOTICE = "篇幅较长，完整内容见附件。"


def prepare_text_delivery(
    text: str,
    limit: int = INLINE_REPLY_LIMIT,
) -> tuple[str, str | None]:
    """Return one inline reply and, for long answers, a document body."""
    cleaned = (text or "").strip()
    if not cleaned:
        return "", None
    if len(cleaned) <= limit:
        return cleaned, None

    preview = cleaned[:1200]
    boundary = max(preview.rfind('\n\n'), preview.rfind('。'))
    if boundary >= 300:preview = preview[:boundary+1]
    document = f"完整回复\n\n{cleaned}\n"
    return preview.rstrip() + '\n\n…' + LONG_REPLY_NOTICE, document
