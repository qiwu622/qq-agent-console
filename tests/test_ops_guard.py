import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp import web, ClientSession
from infra.ops_guard.core import Journal, addressed, circuit, recovery_allowed
from infra.ops_guard.gateway import Gateway
from infra.ops_guard.monitor import build_snapshot


def event(mid=1, user=123, group=None, text='你好'):
    d = {'post_type':'message', 'self_id':999, 'user_id':user, 'message_id':mid,
         'message_type':'group' if group else 'private', 'sub_type':'normal' if group else 'friend',
         'time':time.time(), 'message':[{'type':'text','data':{'text':text}}]}
    if group:
        d['group_id'] = group
        d['message'].append({'type':'at', 'data':{'qq':'999'}})
    return d


class PolicyTests(unittest.TestCase):
    def test_dedup_persists_uncertain_delivery_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'db'; j=Journal(p)
            self.assertTrue(j.claim('999:12','standby'))
            j.mark('999:12','sending'); j.db.close()
            j=Journal(p)
            self.assertFalse(j.claim('999:12','primary'))
            self.assertEqual(j.db.execute('SELECT state FROM messages').fetchone()[0], 'interrupted_unknown')
            j.db.close()

    def test_distinct_identical_messages_not_deduplicated(self):
        with tempfile.TemporaryDirectory() as d:
            j=Journal(Path(d)/'db')
            self.assertTrue(j.claim('999:1','primary')); self.assertTrue(j.claim('999:2','primary'))
            j.db.close()

    def test_domestic_diagnostic_cooldown_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'db';j=Journal(p)
            key=j.begin_diagnostic([{'realm':'intl','reason':'HTTP_503'}], now=1000)
            self.assertIsNotNone(key);j.db.close();j=Journal(p)
            self.assertEqual(j.diagnostics()[0]['state'],'interrupted')
            self.assertIsNone(j.begin_diagnostic([],now=1100))
            self.assertIsNotNone(j.begin_diagnostic([],now=1601));j.db.close()

    def test_circuit_requires_repeated_failure_and_recovery(self):
        s={}
        for n in range(2):s=circuit(s,False,n);self.assertFalse(s['down'])
        s=circuit(s,False,3);self.assertTrue(s['down'])
        for n in range(2):s=circuit(s,True,n+4);self.assertTrue(s['down'])
        self.assertFalse(circuit(s,True,7)['down'])

    def test_repairs_never_restart_active_or_manually_stopped(self):
        for status in ['active','inactive','activating','unknown']:
            self.assertFalse(recovery_allowed([],state=status,now=1000,allow=True))
        self.assertTrue(recovery_allowed([],state='failed',now=1000,allow=True))
        self.assertFalse(recovery_allowed([],state='failed',now=1000,allow=False))
        self.assertFalse(recovery_allowed([950],state='failed',now=1000,allow=True))
        self.assertFalse(recovery_allowed([1,2],state='failed',now=10000,allow=True))

    def test_mentions_and_temp_private_and_self(self):
        c={'admin_id':123,'groups':['456']}
        self.assertTrue(addressed(event(group=456),c))
        self.assertFalse(addressed(event(group=789),c))
        e=event(group=456);e['message']=e['message'][:1];self.assertFalse(addressed(e,c))
        e=event();e['sub_type']='group';self.assertFalse(addressed(e,c))
        self.assertFalse(addressed(event(user=999),c))

    def test_incidents_notify_once_and_confirm_recovery(self):
        state={};host={'name':'AWS','reachable':True,'checks':[{'id':'hapi','ok':False,'detail':'down','scopes':['public']}]}
        for n in range(3):snap=build_snapshot(state,[host],n)
        self.assertTrue(snap['primary_down']['public']);self.assertFalse(snap['primary_down']['admin'])
        self.assertEqual(len(snap['notifications']),1)
        self.assertEqual(len(build_snapshot(state,[host],4)['notifications']),1)
        host['checks'][0].update(ok=True,detail='healthy')
        for n in range(3):snap=build_snapshot(state,[host],5+n)
        self.assertFalse(snap['primary_down']['public']);self.assertEqual(len(snap['notifications']),2)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_presence_and_empty_messages_do_not_reach_primary_or_standby(self):
        self.g.answer=AsyncMock();self.g.deliver=AsyncMock()
        for connected in [False,True]:
            ws=AsyncMock();ws.closed=False;self.g.primary=ws if connected else None
            for e in [event(text=''),event(text='   '),event(text='',group=456),
                      {'post_type':'notice','notice_type':'input_status','user_id':123}]:
                await self.g.event(e)
            ws.send_json.assert_not_called()
        self.assertFalse(self.g.work)
        self.g.answer.assert_not_called();self.g.deliver.assert_not_called()
        self.assertEqual(self.g.journal.db.execute('SELECT count(*) FROM messages').fetchone()[0],0)

    async def test_muted_ops_notices_stay_local_and_do_not_replay(self):
        self.g.rpc=AsyncMock()
        self.g.snapshot=lambda:{'notifications':[{'id':'incident','text':'alert'}]}
        key=self.g.journal.begin_diagnostic([])
        self.g.journal.finish_diagnostic(key,'complete','diagnosis')
        await self.g.publish_notifications()
        self.g.rpc.assert_not_called()
        self.assertEqual([r[0] for r in self.g.journal.db.execute('SELECT state FROM notices')],['suppressed','suppressed'])
        self.g.c['qq_notifications_enabled']=True
        self.g.napcat=AsyncMock();self.g.napcat.closed=False
        await self.g.publish_notifications()
        self.g.rpc.assert_not_called()

    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();d=Path(self.tmp.name)
        self.config={'journal':str(d/'db'),'snapshot':str(d/'state'), 'self_id':999,
                     'admin_id':123,'onebot_token':'nap-secret','control_token':'ctl-secret',
                     'primary_ws':'http://127.0.0.1:1/ws','providers':[]}
        self.g=Gateway(self.config)

    async def asyncTearDown(self):
        await asyncio.gather(*self.g.work,return_exceptions=True)
        self.g.journal.db.close();self.tmp.cleanup()

    async def test_healthy_forward_only_once(self):
        ws=AsyncMock();ws.closed=False;self.g.primary=ws
        self.g.answer=AsyncMock()
        await self.g.event(event());await self.g.event(event())
        ws.send_json.assert_awaited_once();self.g.answer.assert_not_awaited()

    async def test_reconnect_does_not_forward_old_messages_even_when_primary_healthy(self):
        ws=AsyncMock();ws.closed=False;self.g.primary=ws;self.g.answer=AsyncMock()
        e=event();e['time']=time.time()-3600
        await self.g.event(e);await self.g.event(e)
        ws.send_json.assert_not_awaited();self.g.answer.assert_not_awaited()
        self.assertEqual(self.g.journal.db.execute('SELECT state FROM messages').fetchone()[0], 'expired_not_replayed')

    async def test_invalid_timestamp_cannot_bypass_reconnect_filter(self):
        ws=AsyncMock();ws.closed=False;self.g.primary=ws
        for i,timestamp in enumerate(('bad',float('nan'),float('inf'),None)):
            e=event(100+i);e['time']=timestamp
            await self.g.event(e)
        ws.send_json.assert_not_awaited()

    async def test_primary_send_uncertain_never_falls_back(self):
        ws=AsyncMock();ws.closed=False;ws.send_json.side_effect=ConnectionError();self.g.primary=ws
        self.g.answer=AsyncMock()
        await self.g.event(event());await self.g.event(event())
        self.g.answer.assert_not_awaited()
        self.assertEqual(self.g.journal.db.execute('SELECT state FROM messages').fetchone()[0],'forward_unknown')

    async def test_backup_claim_is_not_replayed_on_primary_recovery(self):
        self.g.answer=AsyncMock(return_value='备用');self.g.rpc=AsyncMock(return_value={'status':'ok','retcode':0,'data':{'message_id':9}})
        e=event();await self.g.event(e);await asyncio.gather(*self.g.work)
        ws=AsyncMock();ws.closed=False;self.g.primary=ws
        await self.g.event(e)
        ws.send_json.assert_not_awaited();self.g.answer.assert_awaited_once()
        self.assertEqual(self.g.rpc.call_args.args[0],'send_private_msg')

    async def test_receipt_loss_no_blind_resend(self):
        self.g.answer=AsyncMock(return_value='备用');self.g.rpc=AsyncMock(side_effect=asyncio.TimeoutError())
        await self.g.event(event());await asyncio.gather(*self.g.work);await self.g.event(event())
        self.g.rpc.assert_awaited_once()
        self.assertEqual(self.g.journal.db.execute('SELECT state FROM messages').fetchone()[0],'delivery_unknown')

    async def test_no_cross_sender_reply_or_admin_access(self):
        self.g.answer=AsyncMock(return_value='backup');self.g.rpc=AsyncMock(return_value={'status':'ok','retcode':0,'data':{'message_id':9}})
        await self.g.event(event(1,100,456));await self.g.event(event(2,200,789))
        await asyncio.gather(*self.g.work)
        self.assertEqual({call.args[1]['group_id'] for call in self.g.rpc.call_args_list},{456,789})
        ws=AsyncMock();ws.closed=False;self.g.primary=ws
        await self.g.event(event(3,200,None,'运维状态'));ws.send_json.assert_awaited_once()

    async def test_old_event_and_attachments_never_invent_completion(self):
        self.g.answer=AsyncMock();self.g.rpc=AsyncMock(return_value={'status':'ok','retcode':0,'data':{'message_id':9}})
        e=event();e['time']=time.time()-600;await self.g.event(e);self.g.answer.assert_not_awaited()
        e=event(2);e['message'].append({'type':'image','data':{'file':'secret'}})
        await self.g.event(e);await asyncio.gather(*self.g.work);self.g.answer.assert_not_awaited()
        self.assertIn('无法确认附件',self.g.rpc.call_args.args[1]['message'][1]['data']['text'])

    async def test_model_failover_requires_full_response(self):
        calls=[]
        async def first(r):calls.append(1);return web.json_response({'choices':[{'message':{'content':'partial'},'finish_reason':'length'}]})
        async def second(r):calls.append(2);return web.json_response({'choices':[{'message':{'content':'complete'},'finish_reason':'stop'}]})
        app=web.Application();app.router.add_post('/first',first);app.router.add_post('/second',second)
        runner=web.AppRunner(app);await runner.setup();site=web.TCPSite(runner,'127.0.0.1',0);await site.start()
        port=site._server.sockets[0].getsockname()[1]
        self.g.c['providers']=[{'url':f'http://127.0.0.1:{port}/{p}','key':'mock','model':p} for p in ['first','second']]
        async with ClientSession() as http:
            self.g.http=http;result=await self.g.answer('test')
        await runner.cleanup();self.assertEqual(calls,[1,2]);self.assertIn('complete',result);self.assertNotIn('partial',result)

    async def test_cn_fallback_runs_sanitized_inspection_once(self):
        self.g.c['providers']=[{'realm':r,'model':'deepseek-v4.1-flash'} for r in ['intl','cn']]
        calls=[]
        async def model(p,messages):
            calls.append((p['realm'],messages))
            if p['realm']=='intl':return None,'HTTP_503'
            return '国内站完整结果',None
        self.g.model_call=AsyncMock(side_effect=model)
        result=await self.g.answer('private-user-text')
        await asyncio.gather(*self.g.work)
        self.assertIn('国内站完整结果',result)
        self.assertEqual([c[0] for c in calls],['intl','cn','cn'])
        self.assertNotIn('private-user-text',json.dumps(calls[-1]))
        self.assertIn('HTTP_503',json.dumps(calls[-1]))
        self.assertEqual(self.g.journal.diagnostics()[0]['state'],'checked')
        await self.g.answer('second request');await asyncio.gather(*self.g.work)
        self.assertEqual(len(calls),5)

    async def test_intl_success_does_not_spend_domestic_credits(self):
        self.g.c['providers']=[{'realm':r,'model':'deepseek-v4.1-flash'} for r in ['intl','cn']]
        self.g.model_call=AsyncMock(return_value=('ok',None))
        await self.g.answer('test')
        self.g.model_call.assert_awaited_once();self.assertEqual(self.g.journal.diagnostics(),[])

    async def test_both_realms_fail_records_no_fake_repair(self):
        self.g.c['providers']=[{'realm':r,'model':'deepseek-v4.1-flash'} for r in ['intl','cn']]
        self.g.model_call=AsyncMock(return_value=(None,'HTTP_429'))
        text=await self.g.answer('test')
        self.assertIn('未返回完整结果',text)
        self.assertEqual(self.g.model_call.await_count,2)
        self.assertEqual(self.g.journal.diagnostics()[0]['state'],'failed')

    async def test_lifecycle_arriving_before_primary_is_retained(self):
        lifecycle={'post_type':'meta_event','meta_event_type':'lifecycle','sub_type':'connect','self_id':999}
        await self.g.event(lifecycle)
        self.assertEqual(self.g.lifecycle,lifecycle)


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_websocket_passthrough_and_failover(self):
        with tempfile.TemporaryDirectory() as d:
            primary_events=[];primary_connections=[];rpc=[]
            async def upstream(req):
                ws=web.WebSocketResponse();await ws.prepare(req);primary_connections.append(ws)
                async for msg in ws:
                    value=json.loads(msg.data);primary_events.append(value)
                    if value.get('message_id')==1:
                        await ws.send_json({'action':'get_status','echo':'primary-1'})
                return ws
            primary_app=web.Application();primary_app.router.add_get('/ws',upstream)
            pr=web.AppRunner(primary_app);await pr.setup();ps=web.TCPSite(pr,'127.0.0.1',0);await ps.start();pp=ps._server.sockets[0].getsockname()[1]
            c={'journal':str(Path(d)/'db'),'snapshot':str(Path(d)/'state'),'admin_id':123,'self_id':999,
               'onebot_token':'secret','control_token':'ctl','primary_ws':f'http://127.0.0.1:{pp}/ws','providers':[]}
            g=Gateway(c);g.answer=AsyncMock(return_value='backup works')
            gr=web.AppRunner(g.app());await gr.setup();gs=web.TCPSite(gr,'127.0.0.1',0);await gs.start();gp=gs._server.sockets[0].getsockname()[1]
            async with ClientSession() as http:
                async with http.get(f'http://127.0.0.1:{gp}/status') as r:self.assertEqual(r.status,401)
                async with http.ws_connect(f'http://127.0.0.1:{gp}/ws',headers={'Authorization':'Bearer secret','X-Self-ID':'999','X-Client-Role':'Universal'}) as ws:
                    await ws.send_json({'post_type':'meta_event','meta_event_type':'lifecycle','sub_type':'connect','self_id':999})
                    for _ in range(100):
                        if g.primary is not None:break
                        await asyncio.sleep(.01)
                    await ws.send_json(event(1));action=await ws.receive_json(timeout=2);self.assertEqual(action['echo'],'primary-1')
                    await ws.send_json({'status':'ok','retcode':0,'data':{},'echo':'primary-1'})
                    Path(c['snapshot']).write_text(json.dumps({'at':time.time(),'primary_down':{'admin':True},'hosts':[],'incidents':[]}))
                    await ws.send_json(event(2));reply=await ws.receive_json(timeout=2)
                    self.assertEqual(reply['action'],'send_private_msg');self.assertEqual(reply['params']['user_id'],123)
                    await ws.send_json({'echo':reply['echo'],'status':'ok','retcode':0,'data':{'message_id':66}})
                    await asyncio.sleep(.05)
                    self.assertFalse(any(e.get('message_id')==2 for e in primary_events))
                    self.assertTrue(any(e.get('echo')=='primary-1' for e in primary_events))
                    self.assertTrue(any(e.get('meta_event_type')=='lifecycle' for e in primary_events))
            await gr.cleanup();await pr.cleanup()


if __name__=='__main__':unittest.main()
