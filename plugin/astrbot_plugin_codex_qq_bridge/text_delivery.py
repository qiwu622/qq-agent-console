from __future__ import annotations


INLINE_REPLY_LIMIT = 400
LONG_REPLY_NOTICE = "内容比较多，企鹅娘已经整理成一份详细文档发给你啦。"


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

    document = f"企鹅娘的详细回复\n\n{cleaned}\n"
    return LONG_REPLY_NOTICE, document
