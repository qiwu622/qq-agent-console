"""Exercise real HTTP, canonical SQLite schemas, auth boundaries and receipts."""
import ast
import asyncio
import importlib.util
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from aiohttp import web, CookieJar
from aiohttp.test_utils import TestClient, TestServer
from infra.admin_panel.app import create_app, PREFIX
from infra.admin_panel.state import ApiFailure, PanelState
from infra.admin_panel.integrations import validate_url
from infra.admin_panel.model_validation import fingerprint


def canonical_schema(path):
    """Use production schema literals, so drift is exercised without importing AstrBot."""
    with closing(sqlite3.connect(path)) as db:
        for name in ('store.py','task_ledger.py','conversation_state.py'):
            tree=ast.parse((ROOT/'plugin/astrbot_plugin_codex_qq_bridge'/name).read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr=='executescript' and isinstance(node.args[0],ast.Constant):
                    db.executescript(node.args[0].value)


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.db=self.root/'bridge.db'
        canonical_schema(self.db)
        self.cfgfile=self.root/'bridge.json'
        self.cfgfile.write_text(json.dumps(dict(model='glm-5.3-flash',reasoning_effort='max')))
        self.login_calls=[]
        async def auth(request):
            d=await request.json(); self.login_calls.append(d)
            if d.get('password')=='twofactor' and d.get('code')!='123456':
                return web.json_response(dict(status='error',data=dict(totp_required=True)),status=401)
            if d.get('username')!='admin' or d.get('password') not in (' good password ','twofactor'):
                return web.json_response(dict(status='error',data={}),status=401)
            return web.json_response(dict(status='ok',data=dict(username='admin',token='upstream-secret')))
        authapp=web.Application(); authapp.router.add_post('/login',auth)
        self.auth=TestServer(authapp); await self.auth.start_server()
        self.config=dict(stateDir=str(self.root/'panel'),bridgeDb=str(self.db),bridgeConfig=str(self.cfgfile),origin='https://example.test',secureCookies=False,authUrl=str(self.auth.make_url('/login')),runtimeEnabled=True,nativeProviderId='native')
        self.app=create_app(self.config)
        self.panel=self.app['panel']
        self.panel.connections.hapi=AsyncMock(return_value={'sessions':[]})
        self.client=TestClient(TestServer(self.app),cookie_jar=CookieJar(unsafe=True)); await self.client.start_server()
        self.csrf=''
        self.panel.state.put('provider','native',dict(label='Native',protocol='openai_compatible',baseUrl='https://example.com/api/v3',websiteUrl='',createdAt='today',credentialStatus='untested',discoveredModelsCount=0),secret='sk-test-private-credential',create=True)
        self.panel.state.put('profile','admin',dict(scope='admin',label='Admin',harnessId='codex',providerId='native',modelId='glm-5.3-flash',reasoningEffort='max',version=1,applicationStatus='future_only'),create=True)

    async def asyncTearDown(self):
        await self.client.close(); await self.auth.close(); self.tmp.cleanup()

    async def login(self,password=' good password ',code=''):
        r=await self.client.post(PREFIX+'/auth/login',headers={'Origin':self.config['origin']},json=dict(username='admin',password=password,code=code))
        result=await r.json()
        if r.status==200:self.csrf=result['csrfToken']
        return r,result

    async def mutate(self,method,path,value,csrf=True,origin=True):
        headers={}
        if csrf:headers['X-CSRF-Token']=self.csrf
        if origin:headers['Origin']=self.config['origin']
        r=await self.client.request(method,PREFIX+path,headers=headers,json=value)
        return r,await r.json()

    async def test_login_reuses_auth_and_preserves_whitespace(self):
        r,d=await self.login(); self.assertEqual(r.status,200)
        self.assertEqual(self.login_calls[-1]['password'],' good password ')
        self.assertNotIn('upstream-secret',json.dumps(d))
        self.assertIn('HttpOnly',r.headers['Set-Cookie']); self.assertIn('SameSite=Strict',r.headers['Set-Cookie'])
        r=await self.client.get(PREFIX+'/bootstrap'); self.assertEqual(r.status,200)
        await self.mutate('POST','/auth/logout',{})
        r=await self.client.get(PREFIX+'/tasks'); self.assertEqual(r.status,401)

    async def test_totp_and_no_recovery_side_effect(self):
        r,d=await self.login('twofactor'); self.assertEqual(d['error']['code'],'TOTP_REQUIRED')
        r,d=await self.login('twofactor','recovery'); self.assertEqual(r.status,400)
        self.assertEqual(len(self.login_calls),1)
        r,d=await self.login('twofactor','123456'); self.assertEqual(r.status,200)

    async def test_all_reads_require_auth_and_no_demo_fallback(self):
        for path in ('/bootstrap','/tasks','/providers','/profiles','/conversations','/system','/attachments/x'):
            r=await self.client.get(PREFIX+path); self.assertEqual(r.status,401,path)
            self.assertEqual(r.headers['Cache-Control'],'no-store')

    async def test_csrf_and_origin_checked_before_mutations(self):
        await self.login()
        for csrf,origin in ((False,True),(True,False),(False,False)):
            r,d=await self.mutate('POST','/providers',{},csrf,origin);self.assertEqual(r.status,403)
        self.assertEqual(len(self.panel.state.list('provider')),1)

    async def test_provider_secrets_encrypted_and_cas(self):
        await self.login()
        draft=dict(label='New',protocol='anthropic',baseUrl='https://api.anthropic.com',apiKey='sk-new-test-secret-value')
        r,p=await self.mutate('POST','/providers',draft);self.assertEqual(r.status,200)
        self.assertNotIn('sk-new',json.dumps(p)); self.assertNotIn('apiKey',p)
        with self.panel.state.db() as db:
            row=db.execute("SELECT secret,body FROM entities WHERE id=?",(p['id'],)).fetchone()
            self.assertNotIn(b'sk-new',row['secret']);self.assertNotIn('sk-new',row['body'])
        r,d=await self.mutate('PUT','/providers/'+p['id'],dict(label='edited',expectedVersion=999));self.assertEqual(r.status,409)
        r,d=await self.mutate('PUT','/providers/'+p['id'],dict(baseUrl='https://another.test',expectedVersion=p['version']));self.assertEqual(d['error']['code'],'CREDENTIAL_ORIGIN_CHANGED')

    async def test_profiles_wait_for_matching_runtime_ack(self):
        await self.login()
        candidate={**self.panel.state.get('profile','admin'),'modelId':'next-model'}
        self.panel.state.put('model_validation','next-model-observation',dict(status='passed',fingerprint=fingerprint(self.panel.state,candidate),createdAt='today',checks=[dict(capability=c,status='passed') for c in ('text','tools','images')]),create=True)
        r,p=await self.mutate('PUT','/profiles/admin',dict(expectedVersion=1,modelId='next-model'))
        self.assertEqual(r.status,200);self.assertEqual(p['applicationStatus'],'future_only')
        handoff=json.loads((self.root/'admin-panel/runtime-profiles.json').read_text())
        self.assertEqual(handoff['profiles']['admin']['modelId'],'next-model')
        self.assertNotIn('apiKey',json.dumps(handoff))
        ack=self.root/'admin-panel/applied-admin.json'
        ack.write_text(json.dumps(dict(profileVersion=1,modelId='old',harnessId='codex')))
        observed=self.panel.observed_profiles()[0]
        self.assertEqual(observed['applicationStatus'],'future_only')
        self.assertEqual(observed['effectiveSessionProfileVersion'],1)
        self.assertEqual(observed['effectiveSessionModelId'],'old')
        ack.write_text(json.dumps(dict(profileVersion=p['version'],modelId='next-model',harnessId='codex')))
        self.assertEqual(self.panel.observed_profiles()[0]['applicationStatus'],'effective')
        self.assertEqual(self.panel.observed_profiles()[0]['effectiveSessionProfileVersion'],p['version'])
        r,d=await self.mutate('PUT','/profiles/admin',dict(expectedVersion=p['version'],harnessId='deepseek-harness'))
        self.assertEqual(r.status,422)

    async def test_published_relay_machine_policy_comes_from_server_config(self):
        self.panel.publish_profiles()
        path = self.root/'admin-panel/runtime-profiles.json'
        self.assertEqual(json.loads(path.read_text())['providerRelayMachines'],
                         {'admin':['server-admin'],'public':['qq-public']})
        self.panel.config['providerRelayMachines'] = {'admin':['custom-admin'],'public':['custom-public']}
        self.panel.publish_profiles()
        self.assertEqual(json.loads(path.read_text())['providerRelayMachines'],
                         self.panel.config['providerRelayMachines'])

    async def test_routed_ack_needs_matching_worker_evidence(self):
        self.panel.config['providerRelayEnabled'] = True
        self.panel.publish_profiles()
        profile = self.panel.state.get('profile', 'admin')
        path = self.root/'admin-panel/applied-admin.json'
        ack = dict(profileVersion=profile['version'], modelId=profile['modelId'],
                   harnessId=profile['harnessId'], providerId=profile['providerId'],
                   runtimeModelId=profile['runtimeModelId'])
        for evidence in ({}, {'machineHost':'qq-pc','machineId':'pc-id'},
                         {'machineHost':'server-admin','machineId':''}):
            with self.subTest(evidence=evidence):
                path.write_text(json.dumps({**ack, **evidence}))
                self.assertEqual(self.panel.observed_profiles()[0]['applicationStatus'], 'future_only')
        path.write_text(json.dumps({**ack, 'machineHost':'server-admin', 'machineId':'admin-id'}))
        self.assertEqual(self.panel.observed_profiles()[0]['applicationStatus'], 'effective')
        self.panel.config['providerRelayMachines'] = {'admin':['new-admin'], 'public':['qq-public']}
        self.assertEqual(self.panel.observed_profiles()[0]['publicationStatus'], 'unpublished')
        self.panel.publish_profiles()
        self.assertEqual(self.panel.observed_profiles()[0]['applicationStatus'], 'future_only')

    async def test_task_completion_and_delivery_independent(self):
        await self.login(); now=time.time()
        with self.panel.state.bridge(True) as db:
            db.execute("INSERT INTO chats VALUES('u','private','1','w',NULL,NULL,'server',?,?)",(now,now))
            db.execute("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at) VALUES('t','u','1','四图任务','hapi','server','completed','结果',?,?,?,?)",(now,now,now,now))
            db.execute("INSERT INTO qq_reply_outbox VALUES('u','t','m','r','identity','final','unknown','',?)",(now,))
        r=await self.client.get(PREFIX+'/tasks/t');t=await r.json()
        self.assertEqual(r.status,200);self.assertEqual(t['executionStatus'],'completed');self.assertEqual(t['deliveryStatus'],'unknown')
        with self.panel.state.bridge(True) as db:db.execute("UPDATE qq_reply_outbox SET state='sent',receipt=? WHERE task_id='t'", (json.dumps([{'transport':'onebot','message_id':123}]),))
        r=await self.client.get(PREFIX+'/tasks/t');self.assertEqual((await r.json())['deliveryStatus'],'delivered')

    async def test_knowledge_conflict_does_not_replace_other_record(self):
        await self.login()
        r,a=await self.mutate('POST','/knowledge',dict(title='A',content='One',scope='global'))
        r,b=await self.mutate('POST','/knowledge',dict(title='B',content='Two',scope='global'))
        r,d=await self.mutate('PUT','/knowledge/'+b['id'],dict(title='A',content='changed',scope='global',expectedVersion=b['version']))
        self.assertEqual(r.status,409);self.assertEqual(len(self.panel.ledger.knowledge()),2)
        r,d=await self.mutate('DELETE','/knowledge/'+a['id'],dict(expectedVersion=a['version']))
        self.assertEqual(r.status,200)
        with self.panel.state.bridge() as db:self.assertEqual(db.execute('SELECT count(*) FROM knowledge_versions WHERE entry_id=?',(a['id'],)).fetchone()[0],1)

    async def test_mutation_restart_dedup_no_replay(self):
        p=dict(action='reconcile',taskId='t')
        op,new=self.panel.state.reserve_operation('request-001',p);self.assertTrue(new)
        again,new=self.panel.state.reserve_operation('request-001',p);self.assertFalse(new);self.assertEqual(op['id'],again['id'])
        with self.assertRaises(ApiFailure):self.panel.state.reserve_operation('request-001',dict(action='stop',taskId='t'))
        self.panel.state.recover();self.assertEqual(self.panel.state.operation(op['id'])['status'],'unknown')

    async def test_private_endpoints_rejected(self):
        for url in ('http://public.test','https://127.0.0.1','https://169.254.169.254/latest','https://[::1]','https://user:pass@host.test','https://test/?secret=x'):
            with self.assertRaises(ApiFailure,msg=url):validate_url(url)

    async def test_overview_uses_beijing_day_boundaries(self):
        await self.login()
        self.panel.nodes=AsyncMock(return_value=[])
        self.panel.health.components=AsyncMock(return_value=[])
        now=datetime(2026,10,11,16,30,tzinfo=timezone.utc).timestamp()
        with self.panel.state.bridge(True) as db:
            for name,stamp in [('today',now-60),('yesterday',now-1860),('tomorrow',now+84600)]:
                db.execute("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at) VALUES(?,'u','1','test','hapi','server','completed','result',?,?,?,?)",(name,stamp,stamp,stamp,stamp))
        with patch('infra.admin_panel.app.time.time',return_value=now):
            r=await self.client.get(PREFIX+'/overview');data=await r.json()
        self.assertEqual(r.status,200)
        self.assertEqual(data['counts']['todayTasksTotal'],1)
        self.assertEqual(data['reportingTimezone'],'Asia/Shanghai')

    async def test_overview_today_total_is_not_capped_by_task_list(self):
        await self.login()
        self.panel.nodes=AsyncMock(return_value=[])
        self.panel.health.components=AsyncMock(return_value=[])
        now=datetime(2026,10,12,5,0,tzinfo=timezone.utc).timestamp()
        with self.panel.state.bridge(True) as db:
            db.executemany("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at) VALUES(?,'u','1','test','hapi','server','completed','result',?,?,?,?)",[(str(i),now,now,now,now) for i in range(510)])
        with patch('infra.admin_panel.app.time.time',return_value=now):
            r=await self.client.get(PREFIX+'/overview');data=await r.json()
        self.assertEqual(r.status,200)
        self.assertEqual(data['counts']['todayTasksTotal'],510)

    async def test_overview_respects_configured_reporting_timezone(self):
        await self.login()
        self.panel.config['reportingTimezone']='UTC'
        self.panel.nodes=AsyncMock(return_value=[])
        self.panel.health.components=AsyncMock(return_value=[])
        now=datetime(2026,10,11,16,30,tzinfo=timezone.utc).timestamp()
        with self.panel.state.bridge(True) as db:
            for name,stamp in [('one',now-60),('two',now-1860)]:
                db.execute("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at) VALUES(?,'u','1','test','hapi','server','completed','result',?,?,?,?)",(name,stamp,stamp,stamp,stamp))
        with patch('infra.admin_panel.app.time.time',return_value=now):
            r=await self.client.get(PREFIX+'/overview');data=await r.json()
        self.assertEqual(r.status,200)
        self.assertEqual(data['counts']['todayTasksTotal'],2)
        self.assertEqual(data['reportingTimezone'],'UTC')

    def seed_large_task_history(self):
        now=time.time()
        with self.panel.state.bridge(True) as db:
            db.executemany("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at) VALUES(?,'u','1','recent task','hapi','server','completed','result',?,?,?,?)",[(f'recent-{i:03}',now,now,now,now) for i in range(505)])
            for name,status in [('legacy-waiting','waiting'),('legacy-delivery-failed','completed')]:
                db.execute("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at) VALUES(?,'u','1',?,'hapi','server',?,'result',?,?,?,?)",(name,name,status,now-1000,now-1000,now-1000,now-1000))
            db.execute("INSERT INTO qq_reply_outbox VALUES('u','legacy-delivery-failed','m','r','hash','final','failed','',?)",(now-1000,))

    async def test_task_search_reaches_history_beyond_recent_limit(self):
        await self.login();self.seed_large_task_history()
        direct=await self.client.get(PREFIX+'/tasks/legacy-waiting')
        self.assertEqual(direct.status,200)
        self.assertEqual((await direct.json())['executionStatus'],'waiting')
        r=await self.client.get(PREFIX+'/tasks',params={'query':'legacy-waiting'})
        self.assertEqual(r.status,200)
        self.assertEqual([t['id'] for t in (await r.json())['items']],['legacy-waiting'])

    async def test_task_status_and_delivery_filters_reach_old_tasks(self):
        await self.login();self.seed_large_task_history()
        for query,expected in [({'executionStatus':'waiting'},'legacy-waiting'),({'deliveryStatus':'failed'},'legacy-delivery-failed')]:
            with self.subTest(query=query):
                r=await self.client.get(PREFIX+'/tasks',params=query)
                self.assertEqual(r.status,200)
                self.assertEqual([t['id'] for t in (await r.json())['items']],[expected])

    async def test_overview_keeps_old_unfinished_tasks_visible(self):
        await self.login();self.seed_large_task_history()
        self.panel.nodes=AsyncMock(return_value=[])
        self.panel.health.components=AsyncMock(return_value=[])
        r=await self.client.get(PREFIX+'/overview');data=await r.json()
        self.assertEqual(r.status,200)
        self.assertEqual(data['counts']['activeTasks'],1)
        self.assertEqual([t['id'] for t in data['activeTasks']],['legacy-waiting'])
        self.assertEqual(data['actionItemsTotal'],506)
        self.assertEqual(len(data['actionItems']),50)

    async def test_task_list_limit_reports_remaining_matches(self):
        await self.login();self.seed_large_task_history()
        r=await self.client.get(PREFIX+'/tasks');data=await r.json()
        self.assertEqual(len(data['items']),500)
        self.assertTrue(data['hasMore'])
        self.assertEqual(data['limit'],500)
        r=await self.client.get(PREFIX+'/tasks',params={'query':'legacy-waiting'});data=await r.json()
        self.assertFalse(data['hasMore'])

    async def test_history_search_matches_sender_text_and_literal_symbols(self):
        await self.login();self.seed_large_task_history();now=time.time()
        with self.panel.state.bridge(True) as db:
            row=db.execute("INSERT INTO messages(umo,message_id,sender_id,sender_name,sent_at,text,created_at) VALUES('u','old-message','1','Änne同学',?,'附件已补充 100%_ready',?)",(now,now)).lastrowid
            db.execute("INSERT INTO conversation_inbox(message_row_id,umo,sender_id,task_id,created_at) VALUES(?,'u','1','legacy-waiting',?)",(row,now))
        for needle in ('änne同学','附件已补充','%_'):
            with self.subTest(needle=needle):
                r=await self.client.get(PREFIX+'/tasks',params={'query':needle})
                self.assertEqual([t['id'] for t in (await r.json())['items']],['legacy-waiting'])
        r=await self.client.get(PREFIX+'/tasks',params={'query':"' OR 1=1 --"})
        self.assertEqual((await r.json())['items'],[])

    def seed_task_groups(self):
        now=time.time()
        statuses={name:name for name in ('queued','running','waiting','blocked','recovering','delegated','pending_approval','failed','cancelled')}
        statuses.update(done_failed='completed',done_unknown='completed',done_sent='completed')
        with self.panel.state.bridge(True) as db:
            for name,status in statuses.items():
                db.execute("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at) VALUES(?,'u','1',?,'hapi','server',?,?, ?,?,?,?)",(name,name,status,'answer' if status=='completed' else '',now,now,now,now))
            db.execute("INSERT INTO qq_reply_outbox VALUES('u','done_failed','m','r','failed','final','failed','',?)",(now,))
            db.execute("INSERT INTO qq_reply_outbox VALUES('u','done_sent','m','r','sent','final','sent',?,?)",(json.dumps([{'transport':'onebot','message_id':17}]),now))

    async def test_workbench_groups_match_task_filters_and_exclude_component_counts(self):
        await self.login();self.seed_task_groups()
        self.panel.nodes=AsyncMock(return_value=[])
        self.panel.health.components=AsyncMock(return_value=[dict(id='qq',name='QQ',status='offline',actionRequired=True)])
        r=await self.client.get(PREFIX+'/overview');data=await r.json()
        active={'queued','running','waiting','blocked','recovering','delegated','pending_approval'}
        attention={'blocked','failed','pending_approval','done_failed','done_unknown'}
        self.assertEqual(data['counts']['activeTasks'],len(active))
        self.assertEqual(data['counts']['actionRequired'],len(attention))
        self.assertEqual(data['counts']['componentActionRequired'],1)
        self.assertEqual({t['id'] for t in data['activeTasks']},active)
        self.assertEqual({t['taskId'] for t in data['actionItems']},attention)
        self.assertEqual(next(t['type'] for t in data['actionItems'] if t['taskId']=='done_failed'),'delivery_failed')
        for group,expected in [('active',active),('action_required',attention)]:
            r=await self.client.get(PREFIX+'/tasks',params={'taskGroup':group})
            self.assertEqual(r.status,200)
            self.assertEqual({t['id'] for t in (await r.json())['items']},expected)

    async def test_task_group_combines_with_search_and_status(self):
        await self.login();self.seed_task_groups()
        for query,expected in [({'taskGroup':'active','executionStatus':'waiting'},{'waiting'}),({'taskGroup':'action_required','query':'done_'},{'done_failed','done_unknown'})]:
            r=await self.client.get(PREFIX+'/tasks',params=query)
            self.assertEqual(r.status,200)
            self.assertEqual({t['id'] for t in (await r.json())['items']},expected)
        r=await self.client.get(PREFIX+'/tasks',params={'taskGroup':'typo'})
        self.assertEqual(r.status,400)


if __name__=='__main__':unittest.main()
