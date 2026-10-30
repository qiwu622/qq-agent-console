"""Real HTTP/SQLite/file checks; simulated QQ CDN, never a real QQ send."""
import asyncio
import json
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient,TestServer
from test_transport_health import ScopedContextServer
from astrbot_plugin_codex_qq_bridge.store import BridgeStore


class AttachmentArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_100_mib_download_archive_and_cli_are_complete(self):
        limit=100*1024*1024
        with tempfile.TemporaryDirectory() as tmp:
            store=BridgeStore(str(Path(tmp)/'bridge.db'));store.ensure_chat('a','private','a')
            async def cdn(request):
                response=web.StreamResponse(headers={'Content-Length':str(limit),'Content-Type':'application/octet-stream'})
                await response.prepare(request)
                for _ in range(100):await response.write(b'x'*1024*1024)
                await response.write_eof();return response
            app=web.Application();app.router.add_get('/file',cdn)
            worker=ScopedContextServer(store,'127.0.0.1',0,local_roots=[Path(tmp)])
            self.assertEqual(worker.max_bytes,limit)
            async with TestClient(TestServer(app)) as remote:
                store.add_message(umo='a',message_id='large',sender_id='a',sender_name='a',sent_at=1,text='large',
                    attachments=[{'kind':'url','url':str(remote.make_url('/file')),'name':'large.bin'}])
                aid=store.message_detail('a','large')['attachments'][0]['id']
                async with aiohttp.ClientSession() as http:
                    worker._http=http
                    raw,_=await worker._cache_remote(store.attachment_source('a',aid))
                self.assertEqual(len(raw),limit);del raw
            path=Path(store.attachment_source('a',aid)['source']['path'])
            self.assertEqual(path.stat().st_size,limit)
            server=web.Application();server.router.add_get('/v1/attachments/{attachment_id}',worker.attachment)
            async with TestClient(TestServer(server)) as client:
                cli=Path(__file__).resolve().parents[1]/'infra/qq-context'
                proc=await asyncio.create_subprocess_exec(sys.executable,str(cli),'--endpoint',str(client.make_url('')).rstrip('/'),
                    '--token',store.issue_context_token('a'),'download',aid,'--output','result.bin',cwd=tmp,
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                _,err=await proc.communicate()
                self.assertEqual(proc.returncode,0,err.decode())
            self.assertEqual((Path(tmp)/'result.bin').stat().st_size,limit)
            with (Path(tmp)/'result.bin').open('rb') as f:
                for _ in range(100):self.assertEqual(f.read(1024*1024),b'x'*1024*1024)
            with path.open('ab') as f:f.write(b'x')
            with self.assertRaises(web.HTTPRequestEntityTooLarge):worker._read_safe_path(str(path))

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
                worker=ScopedContextServer(store,'127.0.0.1',0,local_roots=[Path(tmp)])
                async with aiohttp.ClientSession() as http:
                    worker._http=http
                    raw,mime=await worker._cache_remote(store.attachment_source('a',aid))
                self.assertEqual(raw,b'original file')
                path=Path(store.attachment_source('a',aid)['source']['path'])
                self.assertTrue(path.is_file())
                expired=True
                reopened=ScopedContextServer(store,'127.0.0.1',0,local_roots=[Path(tmp)])
                # Explicit instance roots work on Windows and Linux without
                # weakening the production attachment access policy.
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
            worker=ScopedContextServer(store,'127.0.0.1',0,local_roots=[Path(tmp)])
            async def missing(url):raise web.HTTPBadGateway(text='expired')
            worker._fetch_url=missing
            worker.prefetch_message('a',row)
            await asyncio.gather(*worker._prefetch_jobs.values())
            aid=store.message_detail('a','m')['attachments'][0]['id']
            self.assertEqual(store.attachment_source('a',aid)['source']['kind'],'url')
            with store._connect() as db:
                self.assertTrue(db.execute("SELECT 1 FROM audit_log WHERE action='attachment_archive_failed'").fetchone())


if __name__=='__main__':unittest.main()
