"""Device API reads the authenticated plugin snapshot; never calls QQ or a model."""
import json
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_admin_panel import PanelTests, PREFIX
from infra.admin_panel.state import now_iso


class DesktopPanelTests(PanelTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.monitor_calls=[]; self.response_status=200
        self.snapshot=dict(available=True,workerState='running',total=1,hasMore=False,observedAt=now_iso(),watches=[dict(
            id='watch-1',title='机器人开发',state='watching',autoResume=True,expiresAt=now_iso(2000000000),
            connectionUnconfirmed=False,resumeConfirmed=2,resumeUnconfirmed=1,noticeUnconfirmed=1,lastNoticeAt=now_iso())])
        async def read(request):
            self.monitor_calls.append((request.method,request.path,request.headers.get('Authorization')))
            return web.json_response(self.snapshot,status=self.response_status)
        app=web.Application(); app.router.add_get('/internal/desktop-monitoring',read)
        self.monitor_server=TestServer(app); await self.monitor_server.start_server()
        self.config['health']={'bridgeUrl':str(self.monitor_server.make_url('')).rstrip('/')}
        (self.root/'panel/health-connection.json').write_text(json.dumps({'token':'PRIVATE_OPERATOR_TOKEN'}))

    async def asyncTearDown(self):
        await self.monitor_server.close(); await super().asyncTearDown()

    async def read_devices(self):
        r=await self.client.get(PREFIX+'/devices')
        self.assertEqual(r.status,200)
        return await r.json()

    async def test_devices_snapshot_requires_login_and_uses_operator_token(self):
        r=await self.client.get(PREFIX+'/devices'); self.assertEqual(r.status,401); self.assertEqual(self.monitor_calls,[])
        await self.login(); payload=await self.read_devices()
        self.assertEqual(payload['desktopMonitoring']['workerState'],'running')
        row=payload['desktopMonitoring']['watches'][0]
        self.assertEqual(row['resumeConfirmed'],2);self.assertEqual(row['resumeUnconfirmed'],1)
        self.assertEqual(self.monitor_calls,[('GET','/internal/desktop-monitoring','Bearer PRIVATE_OPERATOR_TOKEN')])
        self.assertNotIn('PRIVATE_OPERATOR_TOKEN',json.dumps(payload))

    async def test_devices_monitor_failure_preserves_executor_nodes(self):
        await self.login(); self.response_status=503; self.snapshot={'error':'PRIVATE_ERROR_SECRET'}
        payload=await self.read_devices()
        self.assertEqual(len(payload['nodes']),2)
        self.assertFalse(payload['desktopMonitoring']['available'])
        self.assertEqual(payload['desktopMonitoring']['workerState'],'unknown')
        self.assertNotIn('PRIVATE_ERROR_SECRET',json.dumps(payload))

    async def test_stopped_worker_does_not_become_running_from_registrations(self):
        await self.login(); self.snapshot['workerState']='stopped'
        payload=await self.read_devices()
        self.assertEqual(payload['desktopMonitoring']['workerState'],'stopped')
        self.assertEqual(len(payload['desktopMonitoring']['watches']),1)

    async def test_old_or_malformed_monitor_snapshots_are_unknown(self):
        await self.login()
        for key,value in [('observedAt','2000-01-01T00:00:00Z'),('workerState','healthy'),('total',False)]:
            old=self.snapshot[key];self.snapshot[key]=value
            payload=await self.read_devices();self.assertFalse(payload['desktopMonitoring']['available'],key)
            self.snapshot[key]=old
        self.snapshot['watches'][0]['resumeConfirmed']='2'
        self.assertFalse((await self.read_devices())['desktopMonitoring']['available'])

    async def test_unconfigured_monitor_channel_does_not_look_empty_and_healthy(self):
        await self.login(); self.config['health']={}
        payload=await self.read_devices()
        self.assertFalse(payload['desktopMonitoring']['available']);self.assertEqual(self.monitor_calls,[])

    async def test_extra_snapshot_fields_are_not_exposed_by_panel(self):
        await self.login(); self.snapshot['token']='PRIVATE_TOKEN'
        self.snapshot['watches'][0]['noticeBody']='PRIVATE_NOTICE_BODY'
        payload=await self.read_devices();self.assertTrue(payload['desktopMonitoring']['available'])
        self.assertNotIn('PRIVATE_',json.dumps(payload))
