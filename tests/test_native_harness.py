import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch,AsyncMock,Mock
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiohttp.test_utils import TestClient, TestServer
from infra.native_harness.service import create_app, Broker, terminal
from infra.native_harness.launcher import command
from test_admin_panel import canonical_schema


class NativeBrokerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root/'bridge.db'
        canonical_schema(self.db)
        cfg = self.root/'config.json'
        cfg.write_text(json.dumps(dict(server_admin_qq='100')))
        self.config = dict(stateDir=str(self.root/'panel'),bridgeDb=str(self.db),bridgeConfig=str(cfg),
                           jobsDir=str(self.root/'jobs'),token='broker-secret',claude='/test/claude',
                           dsh='/test/dsh/lib/bin.js',node='/usr/bin/node',mcp='/test/mcp.py',contextSocket='/test/socket')
        self.app = create_app(self.config)
        self.broker = self.app['broker']
        self.broker.state.put('provider','deepseek',dict(protocol='openai_compatible',baseUrl='https://example.test'),secret='provider-secret',create=True)
        self.profile = self.broker.state.put('profile','public',dict(scope='public',providerId='deepseek',harnessId='deepseek-harness',modelId='model',reasoningEffort='high'),create=True)
        with self.broker.state.bridge(writable=True) as db:
            db.execute("INSERT INTO chats(umo,scope,peer_id,workspace_id,created_at,updated_at) VALUES('group','group','1','workspace',0,0)")
            db.execute('INSERT INTO context_tokens(token_hash,umo,expires_at,created_at) VALUES(?,?,?,?)',
                       (hashlib.sha256(b'context-token').hexdigest(),'group',time.time()+100,0))
        self.pending = asyncio.Event()
        self.starts = []
        async def execute(job):
            self.starts.append(job)
            try:
                await self.pending.wait()
                self.broker.save(job['id'],'completed',dict(terminal=True,text='ok'))
            except asyncio.CancelledError:
                self.broker.save(job['id'],'cancelled',dict(error='cancelled'))
        self.broker.execute = execute
        self.client = TestClient(TestServer(self.app));await self.client.start_server()
        self.headers = {'Authorization':'Bearer broker-secret'}
        self.draft = dict(id='a'*32,scope='public',umo='group',contextToken='context-token',profile=self.profile,prompt='compute 6*7')

    async def asyncTearDown(self):
        await self.client.close();self.temp.cleanup()

    async def submit(self, draft=None, headers=None):
        return await self.client.post('/v1/runs',json=draft or self.draft,headers=headers if headers is not None else self.headers)

    async def test_auth_and_scope_are_checked_before_execution(self):
        self.assertEqual((await self.submit(headers={})).status,401)
        self.assertEqual((await self.submit({**self.draft,'umo':'other'})).status,403)
        self.assertEqual((await self.submit({**self.draft,'contextToken':'expired'})).status,403)
        self.assertEqual((await self.submit({**self.draft,'scope':'admin'})).status,403)
        self.assertFalse(self.starts)

    async def test_execution_slots_allow_two_public_windows_and_keep_admin_independent(self):
        entered=[];ready=asyncio.Event();hold=asyncio.Event()
        async def spawn(*args,**kw):
            entered.append(next(a for a in args if a.startswith('--unit=')))
            if len(entered)==3:ready.set()
            await hold.wait()
        jobs=[{**self.draft,'id':c*32,'scope':scope,'apiKey':'fake'}
              for c,scope in [('a','public'),('b','public'),('c','public'),('d','admin')]]
        tasks=[]
        with patch('infra.native_harness.service.asyncio.create_subprocess_exec',spawn):
            try:
                tasks=[asyncio.create_task(Broker.execute(self.broker,job)) for job in jobs]
                await asyncio.wait_for(ready.wait(),1)
                self.assertEqual(set(entered),{'--unit=qq-native-'+c*32 for c in ('a','b','d')})
            finally:
                for task in tasks:task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)

    async def test_no_silent_fallback_when_profile_changes(self):
        changed={**self.profile,'modelId':'different'}
        self.assertEqual((await self.submit({**self.draft,'profile':changed})).status,409)
        self.assertFalse(self.starts)

    async def test_duplicate_is_observed_not_replayed(self):
        self.assertEqual((await self.submit()).status,202)
        self.assertEqual((await self.submit()).status,200)
        self.assertEqual((await self.submit({**self.draft,'prompt':'another task'})).status,409)
        self.assertEqual(len(self.starts),1)
        self.assertEqual((await self.submit({**self.draft,'id':'b'*32})).status,409)
        status=await self.client.get('/v1/runs/'+'a'*32,headers=self.headers)
        self.assertNotIn('secret',await status.text())

    async def test_cancel_and_restart_never_replay_jobs(self):
        await self.submit()
        r=await self.client.post('/v1/runs/'+'a'*32+'/cancel',headers=self.headers)
        self.assertEqual((await r.json())['status'],'cancelled')
        self.broker.save('a'*32,'running',{})
        recovered=Broker(self.config)
        self.assertEqual(recovered.get('a'*32)['status'],'blocked')
        self.assertFalse(recovered.tasks)

    def test_only_terminal_with_matching_model_is_completion(self):
        self.assertIsNone(terminal(dict(type='assistant',result='42'),'claude-code','model'))
        for event in [dict(type='result',subtype='error',result='42'),
                      dict(type='result',subtype='success',result='42',modelUsage={'wrong':{}}),
                      dict(type='result',subtype='success',result='')]:
            with self.assertRaises(RuntimeError):terminal(event,'claude-code','model')
        self.assertTrue(terminal(dict(type='result',subtype='success',result='42',modelUsage={'model':{}}),'claude-code','model')['terminal'])
        self.assertTrue(terminal(dict(type='result',subtype='success',result='42',model='model'),'deepseek-harness','model')['terminal'])

    async def test_late_cancel_does_not_interrupt_terminal_cleanup(self):
        cleanup_started, release_cleanup = asyncio.Event(), asyncio.Event()
        cleaned = []
        async def execute(job):
            self.broker.save(job['id'],'completed',dict(terminal=True,text='42'))
            cleanup_started.set()
            await release_cleanup.wait()
            cleaned.append(job['id'])
        self.broker.execute=execute
        await self.submit()
        await cleanup_started.wait()
        response=await self.client.post('/v1/runs/'+'a'*32+'/cancel',headers=self.headers)
        self.assertEqual((await response.json())['status'],'completed')
        release_cleanup.set()
        await self.broker.tasks['a'*32]
        self.assertEqual(cleaned,['a'*32])

    def test_credentials_never_go_into_argv_and_no_user_hooks(self):
        job={**self.draft,**self.config,'apiKey':'provider-secret','baseUrl':'https://example.test'}
        args,env=command(job,self.root)
        self.assertNotIn('provider-secret',json.dumps(args))
        self.assertNotIn('context-token',json.dumps(args))
        patch_data=json.loads((self.root/'qq.patch.yml').read_text())
        self.assertIn({'id':'tool-bash','disabled':True},patch_data)
        self.assertIn({'id':'headless-runner','disabled':True},patch_data)
        inserted=[row for part in patch_data for row in part.get('insert',[])]
        self.assertTrue(any(row['id']=='qq-headless-runner' and row['name'].endswith('dsh_driver.mjs') for row in inserted))
        self.assertFalse(any(row.get('id')=='headless-runner' and 'name' in row for row in patch_data))
        self.assertEqual(env['DEEPSEEK_API_KEY'],'provider-secret')
        job['profile']={**self.profile,'harnessId':'claude-code'}
        args,env=command(job,self.root)
        self.assertIn('--bare',args)
        self.assertEqual(args[args.index('--tools')+1],'')
        self.assertIn('--strict-mcp-config',args)
        self.assertNotIn('provider-secret',json.dumps(args))

    def test_model_process_has_dynamic_uid_and_only_scoped_socket(self):
        args=self.broker.unit_args(self.draft,self.root/'credential')
        for property in ('DynamicUser=yes','ProtectHome=yes','PrivateTmp=yes','NoNewPrivileges=yes','ProtectSystem=strict'):
            self.assertIn('--property='+property,args)
        self.assertNotIn('--uid=root',args)

    async def test_dead_launcher_client_still_stops_unit_and_redacts_diagnostics(self):
        job={**self.draft,'apiKey':'provider-secret'}
        with self.broker.db() as db:
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?)',(job['id'],'fingerprint','public','group','queued','{}',time.time()))
        process=SimpleNamespace(returncode=1,stdin=SimpleNamespace(write=Mock(),drain=AsyncMock(),close=Mock()),stdout=SimpleNamespace(readline=AsyncMock(return_value=b'')),
            stderr=SimpleNamespace(read=AsyncMock(side_effect=[b'provider-secret context-token',b''])),wait=AsyncMock(return_value=1))
        stop=SimpleNamespace(wait=AsyncMock(return_value=0))
        with patch('asyncio.create_subprocess_exec',new=AsyncMock(side_effect=[process,stop])) as spawn:
            await Broker.execute(self.broker,job)
            self.assertEqual(spawn.await_args_list[1].args,('systemctl','stop','qq-native-'+job['id']))
        self.assertEqual(self.broker.get(job['id'])['status'],'failed')
        log=(self.broker.directory/(job['id']+'.diagnostic.log')).read_text()
        self.assertNotIn('provider-secret',log);self.assertNotIn('context-token',log)
        self.assertFalse((self.broker.directory/(job['id']+'.json')).exists())

    def test_mcp_binding_and_unsupported_image_do_not_write_receipt(self):
        spec=importlib.util.spec_from_file_location('native_test_mcp',Path(__file__).resolve().parents[1]/'infra/qq-context-mcp.py')
        mcp=importlib.util.module_from_spec(spec);spec.loader.exec_module(mcp)
        with patch.dict(os.environ,QQ_CONTEXT_BOUND_TOKEN='own',QQ_CONTEXT_ALLOW_IMAGES='0'):
            with self.assertRaises(ValueError):mcp.execute(dict(token='other',action='tools'))
            with patch.object(mcp,'request',return_value=(b'png','image/png')) as request:
                with self.assertRaises(ValueError):mcp.execute(dict(token='own',action='attachment',attachment_id='image'))
                self.assertEqual(request.call_count,1)


if __name__=='__main__':unittest.main()
