"""Use an actual truncated HTTP body, not a connection-error substitute."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp as real_http
import test_hapi_read_recovery as helpers
from test_bridge import runtime_mod


class TruncatedHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_incomplete_message_poll_is_read_again_without_resubmitting_turn(self):
        fixture = helpers.HapiReadRecoveryTests(); fixture.setUp()
        requests = 0
        faults = []
        async def serve(reader, writer):
            nonlocal requests
            await reader.readuntil(b'\r\n\r\n')
            requests += 1
            body = json.dumps([] if requests == 1 else fixture.done).encode()
            if requests == 2:
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n'+format(len(body),'x').encode()+b'\r\n'+body[:8])
            else:
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '+str(len(body)).encode()+b'\r\nConnection: close\r\n\r\n'+body)
            await writer.drain(); writer.close(); await writer.wait_closed()
        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        url = 'http://127.0.0.1:'+str(server.sockets[0].getsockname()[1])
        try:
            async with real_http.ClientSession() as http:
                async def read(*args, **kwargs):
                    try:
                        async with http.get(url) as response:return await response.json()
                    except real_http.ClientPayloadError:
                        faults.append('ClientPayloadError');raise
                detail = AsyncMock(return_value={'active': True, 'thinking': False})
                with fixture.patches(detail, AsyncMock(side_effect=read)), patch.object(runtime_mod, 'aiohttp', real_http):
                    result = await fixture.runtime._run(chat={'umo':'test'}, mode='server', prompt='original', upload_sources=[])
            self.assertEqual(result.text, 'done'); self.assertTrue(result.terminal)
            self.assertEqual(faults, ['ClientPayloadError']); self.assertEqual(requests, 3)
            fixture.send.assert_awaited_once()
        finally:
            server.close();await server.wait_closed()


if __name__ == '__main__':unittest.main()
