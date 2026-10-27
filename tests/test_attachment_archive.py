"""Real HTTP/SQLite/file checks; simulated QQ CDN, never a real QQ send."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from test_transport_health import ScopedContextServer
from astrbot_plugin_codex_qq_bridge.store import BridgeStore


class AttachmentArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_cdn_is_served_from_durable_scoped_copy_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=BridgeStore(str(Path(tmp)/'bridge.db'))
            store.ensure_chat('a','private','a');store.ensure_chat('b','private','b')
            expired=False; calls=[]
            async def cdn(request):
                calls.append(True)
                return web.Response(status=403) if expired else web.Response(body=b'original file',content_type='text/plain')
            upstream=web.Application();upstream.router.add_get('/file',cdn)
            async with TestClient(TestServer(upstream)) as remote:
                row=store.add_message(umo='a',message_id='m',sender_id='a',sender_name='a',sent_at=1,text='file',
                    attachments=[{'kind':'url','url':str(remote.make_url('/file')),'name':'file.txt'}])
                aid=store.message_detail('a','m')['attachments'][0]['id']
                worker=ScopedContextServer(store,'127.0.0.1',0)
                async with aiohttp.ClientSession() as http:
                    worker._http=http
                    raw,mime=await worker._cache_remote(store.attachment_source('a',aid))
                self.assertEqual(raw,b'original file')
                path=Path(store.attachment_source('a',aid)['source']['path'])
                self.assertTrue(path.is_file())
                expired=True
                reopened=ScopedContextServer(store,'127.0.0.1',0)
                # Tests run on Linux where TemporaryDirectory is under /tmp,
                # matching the production file access policy.
                app=web.Application();app.router.add_get('/v1/attachments/{attachment_id}',reopened.attachment)
                async with TestClient(TestServer(app)) as client:
                    good=store.issue_context_token('a');other=store.issue_context_token('b')
                    response=await client.get('/v1/attachments/'+aid,headers={'Authorization':'Bearer '+good})
                    self.assertEqual(response.status,200)
                    self.assertEqual(await response.read(),b'original file')
                    self.assertEqual((await client.get('/v1/attachments/'+aid,headers={'Authorization':'Bearer '+other})).status,404)
                self.assertEqual(len(calls),1)

    async def test_background_prefetch_handles_cdn_failure_without_claiming_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=BridgeStore(str(Path(tmp)/'bridge.db'));store.ensure_chat('a','private','a')
            row=store.add_message(umo='a',message_id='m',sender_id='a',sender_name='a',sent_at=1,text='file',
                attachments=[{'kind':'url','url':'https://gchat.qpic.cn/missing','name':'file.png'}])
            worker=ScopedContextServer(store,'127.0.0.1',0)
            async def missing(url):raise web.HTTPBadGateway(text='expired')
            worker._fetch_url=missing
            worker.prefetch_message('a',row)
            await asyncio.gather(*worker._prefetch_jobs.values())
            aid=store.message_detail('a','m')['attachments'][0]['id']
            self.assertEqual(store.attachment_source('a',aid)['source']['kind'],'url')
            with store._connect() as db:
                self.assertTrue(db.execute("SELECT 1 FROM audit_log WHERE action='attachment_archive_failed'").fetchone())


if __name__=='__main__':unittest.main()
