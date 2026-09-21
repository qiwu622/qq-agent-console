from __future__ import annotations


class StreamLimitExceeded(ValueError):
    def __init__(self, limit: int, actual_size: int):
        super().__init__("attachment exceeds size limit")
        self.limit = int(limit)
        self.actual_size = int(actual_size)


async def read_stream_limited(stream, limit: int, *, chunk_size: int = 64 * 1024) -> bytes:
    """Read an aiohttp stream to EOF without mistaking one buffered chunk for the file."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in stream.iter_chunked(max(1, int(chunk_size))):
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise StreamLimitExceeded(limit, total)
        chunks.append(chunk)
    return b"".join(chunks)
