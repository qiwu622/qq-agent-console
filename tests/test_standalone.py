"""Real host/core/HTTP/WebSocket flow, only QQ and native worker are local fakes.

Run in a separate process from legacy tests that replace aiohttp in sys.modules.
No QQ recipient or upstream model is contacted.
"""
import asyncio
import json
import sys
import tempfile
import struct
import zlib
import time
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from infra.standalone.config import initialize, load, write_private, validate_endpoint
from infra.standalone.service import create_app
from infra.standalone.onebot import OneBotEvent, DeliveryUnknown
from infra.admin_panel.local_auth import verify


async def eventually(predicate, seconds=8):
    async def wait():
        while not predicate(): await asyncio.sleep(.03)
    await asyncio.wait_for(wait(),seconds)


class StandaloneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.sent=[];self.calls=[];self.jobs={};self.inputs={};self.socket=None
        self.auths=[]
        async def websocket(request):
            self.auths.append(request.headers.get('Authorization'))
            ws=web.WebSocketResponse();await ws.prepare(request);self.socket=ws
            async for frame in ws:
                if frame.type!=aiohttp.WSMsgType.TEXT:continue
                data=json.loads(frame.data);self.calls.append(data)
                action=data['action']
                if action=='drop_action':
                    await ws.close();continue
                result={'user_id':900} if action=='get_login_info' else {'online':True,'good':True}
                if action.startswith('send_'):
                    self.sent.append(data['params']);result={'message_id':len(self.sent)+1000}
                await ws.send_json(dict(status='ok',retcode=0,data=result,echo=data['echo']))
            return ws
        qq=web.Application();qq.router.add_get('/',websocket)
        self.qq=TestServer(qq);await self.qq.start_server();self.addAsyncCleanup(self.qq.close)
        async def submit(request):
            payload=await request.json()
            self.jobs[payload['id']]=dict(payload=payload,status='running',inputCapability='native-steer-v1')
            return web.json_response({'status':'running','inputCapability':'native-steer-v1'},status=202)
        async def status(request):
            job=self.jobs[request.match_info['id']]
            return web.json_response({k:v for k,v in job.items() if k!='payload'})
        async def cancel(request):return web.json_response({'status':'cancelled'})
        async def insert(request):
            payload=await request.json();self.inputs[payload['localId']]=payload
            return web.json_response({'status':'invoked'})
        async def input_status(request):return web.json_response({'status':'invoked'})
        native=web.Application();native.router.add_post('/v1/runs',submit)
        async def health(request):return web.json_response(dict(ok=True,harnesses={'deepseek-harness':True},capabilities=['native-steer-v1']))
        native.router.add_get('/health',health)
        async def image(request):
            def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
            pixel=int(request.match_info['n'])
            png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(bytes([0,pixel,0,0])))+chunk(b'IEND',b'')
            return web.Response(body=png,content_type='image/png')
        native.router.add_get('/image/{n}.png',image)
        native.router.add_get('/v1/runs/{id}',status);native.router.add_post('/v1/runs/{id}/cancel',cancel)
        native.router.add_post('/v1/runs/{id}/inputs',insert)
        native.router.add_get('/v1/runs/{id}/inputs/{local}',input_status)
        native.router.add_post('/v1/runs/{id}/inputs/{local}/cancel',input_status)
        self.native=TestServer(native);await self.native.start_server();self.addAsyncCleanup(self.native.close)
        path=initialize(Path(self.tmp.name)/'instance',admin_qq='111',bot_qq='900',
            onebot_url=str(self.qq.make_url('/')).replace('http:','ws:'),onebot_token='onebot-test-credential',
            username='owner',password='a-local-test-password',origin='http://127.0.0.1:6193',
            api_base='http://127.0.0.1:19999/v1',api_key='synthetic-test-key',model='test-model')
        self.config=load(path)
        bridge=json.loads(Path(self.config['bridgeConfig']).read_text(encoding='utf-8'))
        bridge['context_listen_port']=0
        write_private(self.config['bridgeConfig'],bridge)
        self.data=Path(bridge['data_dir'])
        write_private(self.data/'admin-panel/native-connection.json',dict(endpoint=str(self.native.make_url('')).rstrip('/'),token='test-broker-token'))
        self.app=create_app(self.config)
        self.client=TestClient(TestServer(self.app),cookie_jar=aiohttp.CookieJar(unsafe=True))
        await self.client.start_server();self.addAsyncCleanup(self.client.close)
        self.engine=self.app['engine']
        await asyncio.wait_for(self.app['onebot'].ready.wait(),4)
        self.http=aiohttp.ClientSession();self.addAsyncCleanup(self.http.close)
        context_port=self.engine.context_server._runner.addresses[0][1]
        self.context_url=f'http://127.0.0.1:{context_port}'

    async def event(self, mid, text, sender=111, group=None, parts=None):
        raw=dict(post_type='message',message_type='group' if group else 'private',self_id=900,user_id=sender,
            message_id=mid,time=int(time.time()),sender={'nickname':str(sender)},
            message=parts if parts is not None else [{'type':'text','data':{'text':text}}])
        if group:
            raw['group_id']=group;raw['message'].insert(0,{'type':'at','data':{'qq':'900'}})
        await self.socket.send_json(raw)
        return raw

    async def tool(self, job, name, arguments):
        async with self.http.post(self.context_url+'/v1/tools/'+name,
            headers={'Authorization':'Bearer '+job['payload']['contextToken']},json={'arguments':arguments}) as response:
            return response.status,await response.text()

    async def test_private_live_insert_uses_same_run_and_actual_receipts(self):
        await self.event(1,'检查项目并整理报告')
        await eventually(lambda:len(self.jobs)==1)
        job=next(iter(self.jobs.values()))
        await self.event(2,'补充：先告诉我检查进度，再继续原来的报告')
        await eventually(lambda:bool(self.inputs))
        self.assertEqual(len(self.jobs),1)
        self.assertIn('检查进度',next(iter(self.inputs.values()))['text'])
        status,_=await self.tool(job,'qq_group_reply',dict(message_id='2',reply_id='reply2',kind='progress',text='正在核对项目，报告会继续整理。'))
        self.assertEqual(status,200)
        self.assertEqual(job['status'],'running')
        self.assertTrue(any('正在核对' in str(p) for p in self.sent))
        status,_=await self.tool(job,'qq_group_reply',dict(message_id='1',reply_id='reply1',kind='final',text='项目核对与报告已完成。'))
        self.assertEqual(status,200)
        status,_=await self.tool(job,'qq_group_reply',dict(message_id='2',reply_id='reply2final',kind='final',text='补充要求也已处理。'))
        self.assertEqual(status,200)
        job.update(status='completed',terminal=True,text='GROUP_DONE')
        await eventually(lambda:not self.engine._group_inboxes)
        with self.engine.store._connect() as db:
            rows=db.execute('SELECT task_id,state FROM conversation_inbox ORDER BY message_row_id').fetchall()
            self.assertEqual(len(rows),2)
            self.assertEqual(rows[0]['task_id'],rows[1]['task_id'])
            self.assertTrue(all(r['state']=='completed' for r in rows))
        await self.event(2,'补充：先告诉我检查进度，再继续原来的报告')
        await asyncio.sleep(.2)
        self.assertEqual(len(self.jobs),1)
        self.assertFalse(any(k=='astrbot' or k.startswith('astrbot.') for k in sys.modules))

    async def test_group_private_scope_and_attachment_paths(self):
        await self.event(10,'整理群里的记录',sender=222,group=333)
        await self.event(11,'查看私聊记录',sender=111)
        await eventually(lambda:len(self.jobs)==2)
        group=next(j for j in self.jobs.values() if j['payload']['scope']=='public')
        status,_=await self.tool(group,'qq_group_reply',dict(message_id='11',reply_id='cross',kind='final',text='不能越界'))
        self.assertNotEqual(status,200)
        self.assertEqual(self.sent,[])
        raw=dict(post_type='message',message_type='private',self_id=900,user_id=111,message_id=12,
            message=[{'type':'file','data':{'file':'C:/secrets.txt','name':'secrets.txt'}}])
        event=OneBotEvent(raw,self.app['onebot'],'onebot')
        self.assertEqual(event.get_messages(),[])
        self.assertIn('附件无法读取',event.message_str)
        self.assertEqual(self.engine.ATTACHMENT_DIR,self.data/'attachments/persist')
        with self.assertRaises(web.HTTPForbidden):self.engine.context_server._safe_path(str(Path(self.tmp.name)/'secret'))

    async def test_local_login_csrf_static_and_config_protection(self):
        panel=json.loads(Path(self.config['panelConfig']).read_text(encoding='utf-8'))
        self.assertTrue(verify(panel['localAdmin'],'owner','a-local-test-password'))
        self.assertNotIn('a-local-test-password',json.dumps(panel))
        self.assertNotIn('synthetic-test-key',(self.data/'admin-panel/panel.db').read_bytes().decode('latin1'))
        response=await self.client.get('/admin/api/v1/bootstrap');self.assertEqual(response.status,401)
        response=await self.client.post('/admin/api/v1/auth/login',headers={'Origin':panel['origin']},
            json={'username':'owner','password':'a-local-test-password'})
        self.assertEqual(response.status,200)
        csrf=(await response.json())['csrfToken']
        response=await self.client.put('/admin/api/v1/providers/default',headers={'Origin':panel['origin'],'X-CSRF-Token':csrf},
            json={'expectedVersion':1,'apiKey':'changed-synthetic-key','requestId':'standalone-provider-update'})
        self.assertEqual(response.status,200,await response.text())
        self.assertEqual(self.app['panel'].state.secret('default'),'changed-synthetic-key')
        response=await self.client.get('/admin/api/v1/bootstrap');self.assertEqual(response.status,200)
        nodes=await self.app['panel'].nodes()
        self.assertTrue(all(n['status']=='healthy' and n['harnessId']=='deepseek-harness' for n in nodes))
        response=await self.client.get('/admin/api/v1/harnesses')
        harnesses={h['id']:h for h in (await response.json())['items']}
        self.assertEqual(harnesses['codex']['availability'],'not_connected')
        self.assertEqual(harnesses['deepseek-harness']['availability'],'ready')
        response=await self.client.post('/admin/api/v1/auth/logout',headers={'Origin':panel['origin']},json={})
        self.assertEqual(response.status,403)
        response=await self.client.get('/qq-admin/');self.assertIn(response.status,(200,503))
        with self.assertRaises(ValueError):validate_endpoint('ws://example.com/',('ws','wss'))
        with self.assertRaises(ValueError):
            initialize(Path(self.tmp.name)/'instance',admin_qq='111',bot_qq='900',onebot_url='ws://127.0.0.1',
                onebot_token='x'*20,username='owner',password='a-local-test-password',origin=panel['origin'],
                api_base='https://example.com',api_key='test',model='test')

    async def test_disconnect_never_replays_inflight_action(self):
        with self.assertRaises(DeliveryUnknown):await self.app['onebot'].call_action('drop_action')
        await eventually(lambda:len(self.auths)>=2 and self.app['onebot'].ready.is_set(),seconds=6)
        self.assertEqual(sum(c['action']=='drop_action' for c in self.calls),1)
        self.assertTrue(all(a=='Bearer onebot-test-credential' for a in self.auths))

    async def test_four_images_are_scoped_archived_and_read_separately(self):
        await self.event(20,'稍后给你四张图片，请一起处理')
        await eventually(lambda:bool(self.jobs))
        job=next(iter(self.jobs.values()))
        for i in range(1,5):
            await self.event(20+i,'',parts=[{'type':'image','data':{'url':str(self.native.make_url(f'/image/{i}.png')),'file':f'{i}.png'}}])
        def attachments():
            with self.engine.store._connect() as db:return [dict(r) for r in db.execute('SELECT * FROM attachments ORDER BY message_row_id')]
        await eventually(lambda:len(attachments())==4)
        headers={'Authorization':'Bearer '+job['payload']['contextToken']}
        bodies=[]
        for attachment in attachments():
            async with self.http.get(self.context_url+'/v1/attachments/'+attachment['id'],headers=headers) as response:
                self.assertEqual(response.status,200);bodies.append(await response.read())
        self.assertEqual(len(set(bodies)),4)
        self.assertEqual(len(self.jobs),1)
        self.assertEqual(len(list((self.data/'attachments').glob('*.png'))),4)
        async with self.http.post(self.context_url+'/v1/attachment-receipts',headers=headers,
            json={'attachment_ids':[a['id'] for a in attachments()]}) as response:self.assertEqual(response.status,200)

    async def test_restart_blocks_old_run_and_does_not_replay(self):
        await self.event(30,'检查项目并整理长报告')
        await eventually(lambda:len(self.jobs)==1)
        with self.assertRaises(RuntimeError): create_app(self.config)
        await self.client.close()
        second=create_app(self.config)
        client=TestClient(TestServer(second));await client.start_server();self.addAsyncCleanup(client.close)
        await asyncio.wait_for(second['onebot'].ready.wait(),4)
        await self.event(30,'检查项目并整理长报告')
        await asyncio.sleep(.25)
        self.assertEqual(len(self.jobs),1)
        with second['engine'].store._connect() as db:
            row=db.execute('SELECT state FROM conversation_inbox LIMIT 1').fetchone()
            self.assertEqual(row['state'],'blocked')


if __name__=='__main__':unittest.main()
