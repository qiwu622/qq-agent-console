"""HTTP-seam regressions for immutable provider selection and real probe payloads."""
import asyncio
import base64
import json
import re
import struct
import tempfile
import time
import unittest
import zlib
import aiohttp
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestServer, TestClient
from test_admin_panel import PanelTests
from infra.admin_panel.state import PanelState
from infra.admin_panel.model_validation import EndpointProbe, fingerprint, run_validation
from infra.admin_panel.provider_relay import create_app


class ProbeServer:
    def __init__(self):
        self.calls=[]
        self.fail=False
        self.tool_calls=0
        self.truncated=False
        self.wrong_model=False

    async def response(self, request):
        value=await request.json()
        self.calls.append((value,request.headers.get('Authorization')))
        if self.fail:
            return web.json_response({'error':{'message':'secret-key must not leak'}},status=503)
        items=value.get('input',[])
        if items and items[-1].get('type')=='function_call_output':
            text=items[-1]['output']
        else:
            content=items[0]['content']
            prompt=content[0]['text']
            if 'Call verification_echo' in prompt:
                self.tool_calls+=1
                nonce=re.search(r'nonce ([a-f0-9]+)',prompt).group(1)
                return web.json_response(dict(status='completed',model=value['model'],output=[dict(type='function_call',name='verification_echo',call_id='call_one',arguments=json.dumps({'nonce':nonce}))]))
            images=[x for x in content if x['type']=='input_image']
            if images:
                colors={(255,0,0):'red',(0,220,0):'green',(0,0,255):'blue',(255,255,0):'yellow',(0,0,0):'black',(255,255,255):'white'}
                names=[]
                for item in images:
                    data=base64.b64decode(item['image_url'].split(',')[1])
                    offset=8
                    while offset<len(data):
                        size=struct.unpack('!I',data[offset:offset+4])[0]
                        if data[offset+4:offset+8]==b'IDAT':
                            pixel=tuple(zlib.decompress(data[offset+8:offset+8+size])[1:4])
                            names.append(colors[pixel]);break
                        offset+=12+size
                text=','.join(names)
            else:
                text=prompt.rsplit(' ',1)[-1]
        result=dict(status='completed',model='wrong-model' if self.wrong_model else value['model'],output=[dict(type='message',role='assistant',content=[dict(type='output_text',text=text)])])
        if value.get('stream'):
            response=web.StreamResponse(headers={'Content-Type':'text/event-stream'})
            await response.prepare(request)
            if self.truncated:
                await response.write(b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"partial"}\n\ndata: {"type":')
                await response.write_eof()
                return response
            await response.write(('event: response.completed\r\ndata: '+json.dumps({'type':'response.completed','response':result})+'\r\n\r\n').encode())
            await response.write_eof()
            return response
        return web.json_response(result)


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.state=PanelState(self.root/'panel',self.root/'bridge.db')
        self.upstream=ProbeServer()
        app=web.Application();app.router.add_post('/v1/responses',self.upstream.response)
        self.server=TestServer(app);await self.server.start_server()
        self.provider=self.state.put('provider','p',dict(protocol='openai_compatible',baseUrl=str(self.server.make_url('/v1')),trustedLocalEndpoint=True),secret='secret-key',create=True)
        self.draft=dict(providerId='p',modelId='actual-model',harnessId='codex',reasoningEffort='low')

    async def asyncTearDown(self):
        await self.server.close();self.temp.cleanup()

    async def test_text_native_tools_and_four_images_really_traverse_http(self):
        record=self.state.put('model_validation','v',dict(status='queued',fingerprint=fingerprint(self.state,self.draft),checks=[]),create=True)
        await run_validation(self.state,'v',self.draft)
        result=self.state.get('model_validation','v')
        self.assertEqual(result['status'],'passed')
        self.assertEqual([x['status'] for x in result['checks']],['passed']*3)
        self.assertEqual(len(self.upstream.calls),4)
        self.assertEqual(self.upstream.tool_calls,1)
        self.assertNotIn('secret-key',json.dumps(result))
        images=self.upstream.calls[-1][0]['input'][0]['content'][1:]
        self.assertEqual(len(images),4)
        self.assertEqual(len({x['image_url'] for x in images}),4)

    async def test_provider_error_does_not_echo_secret_or_report_success(self):
        self.upstream.fail=True
        self.state.put('model_validation','v',dict(status='queued',fingerprint=fingerprint(self.state,self.draft),checks=[]),create=True)
        await run_validation(self.state,'v',self.draft)
        result=self.state.get('model_validation','v')
        self.assertEqual(result['status'],'failed')
        self.assertNotIn('secret-key',json.dumps(result))
        self.assertEqual(len(self.upstream.calls),3)  # one attempt per independent capability

    async def test_routes_enforce_scope_and_freeze_credentials_across_edits(self):
        route=self.state.create_route('public',self.provider,'old-model',fingerprint(self.state,self.draft))
        self.state.put('provider','p',{**self.provider,'baseUrl':'https://changed.invalid'},secret='changed-key')
        app=create_app(dict(stateDir=str(self.root/'panel'),bridgeDb=str(self.root/'bridge.db'),scopeTokens={'admin':'a'*32,'public':'b'*32},legacyRoutes={'public':route}))
        client=TestClient(TestServer(app));await client.start_server()
        try:
            payload=dict(model=route,input=[{'role':'user','content':[{'type':'input_text','text':'Verify old-route'}]}])
            r=await client.post('/v1/responses',json=payload,headers={'Authorization':'Bearer '+'a'*32})
            self.assertEqual(r.status,404);self.assertFalse(self.upstream.calls)
            r=await client.post('/v1/responses',json=payload,headers={'Authorization':'Bearer '+'b'*32})
            result=await r.json()
            self.assertEqual(r.status,200)
            self.assertEqual(result['model'],route)
            self.assertEqual(self.upstream.calls[0][0]['model'],'old-model')
            self.assertEqual(self.upstream.calls[0][1],'Bearer secret-key')
            r=await client.post('/v1/responses',json={**payload,'stream':True},headers={'Authorization':'Bearer '+'b'*32})
            stream=await r.text()
            self.assertIn(route,stream);self.assertNotIn('old-model',stream)
            self.assertIn('response.completed',stream)
            r=await client.post('/v1/responses',json={**payload,'model':'old-model'},headers={'Authorization':'Bearer '+'b'*32})
            self.assertEqual(r.status,200);self.assertEqual((await r.json())['model'],'old-model')
            r=await client.post('/v1/responses',json={**payload,'model':'different'},headers={'Authorization':'Bearer '+'b'*32})
            self.assertEqual(r.status,400)
            r=await client.post('/v1/responses',json={**payload,'model':'old-model'},headers={'Authorization':'Bearer '+'a'*32})
            self.assertEqual(r.status,400)
            r=await client.post('/v1/responses',json=payload)
            self.assertEqual(r.status,401)
            self.upstream.fail=True
            r=await client.post('/v1/responses',json=payload,headers={'Authorization':'Bearer '+'b'*32})
            self.assertEqual(r.status,503);self.assertNotIn('secret-key',await r.text())
            self.upstream.fail=False;self.upstream.wrong_model=True
            r=await client.post('/v1/responses',json=payload,headers={'Authorization':'Bearer '+'b'*32})
            self.assertEqual(r.status,502);self.assertEqual((await r.json())['error']['code'],'MODEL_MISMATCH')
            self.upstream.wrong_model=False;self.upstream.truncated=True
            r=await client.post('/v1/responses',json={**payload,'stream':True},headers={'Authorization':'Bearer '+'b'*32})
            try:
                text=await r.text()
            except aiohttp.ClientPayloadError:
                text='connection truncated'
            self.assertNotIn('response.completed',text)
        finally:
            await client.close()


class ProfileSwitchTests(PanelTests):
    async def set_validation(self,draft):
        return self.panel.state.put('model_validation','passed-'+str(time.time_ns()),dict(**draft,status='passed',fingerprint=fingerprint(self.panel.state,draft),createdAt='2099',checks=[dict(capability=x,status='passed') for x in ('text','tools','images')]),create=True)

    async def test_profiles_wait_for_matching_runtime_ack(self):
        # Base regression still uses the real authenticated API, now with an
        # explicit observation before a new model can become the default.
        current=self.panel.state.get('profile','admin')
        await self.set_validation({**current,'modelId':'next-model'})
        await super().test_profiles_wait_for_matching_runtime_ack()

    async def test_validation_needed_and_failed_switch_preserves_old_default(self):
        await self.login()
        before=self.panel.state.get('profile','admin')
        r,d=await self.mutate('PUT','/profiles/admin',dict(expectedVersion=1,modelId='unverified'))
        self.assertEqual(r.status,422)
        self.assertEqual(self.panel.state.get('profile','admin'),before)

    async def test_new_provider_gets_distinct_route_and_restore_keeps_old_snapshot(self):
        await self.login()
        self.panel.config['providerRelayEnabled']=True
        self.panel.publish_profiles()
        self.panel.relay_ready=AsyncMock()
        original=self.panel.state.get('profile','admin')
        provider=self.panel.state.put('provider','other',dict(protocol='openai_compatible',baseUrl='https://other.example/v1'),secret='second-secret',create=True)
        draft={**original,'providerId':'other','modelId':'second-model'}
        await self.set_validation(draft)
        r,selected=await self.mutate('PUT','/profiles/admin',dict(expectedVersion=original['version'],providerId='other',modelId='second-model'))
        self.assertEqual(r.status,200)
        self.assertNotEqual(selected['runtimeModelId'],original['runtimeModelId'])
        self.assertEqual(self.panel.state.route(selected['runtimeModelId'],'admin')['apiKey'],'second-secret')
        self.assertEqual(self.panel.state.route(original['runtimeModelId'],'admin')['modelId'],original['modelId'])
        r,history=await self.mutate('POST','/profiles/admin/restore',dict(expectedVersion=selected['version'],historyVersion=original['version']))
        self.assertEqual(r.status,200)
        self.assertEqual(history['runtimeModelId'],original['runtimeModelId'])
        self.assertEqual(history['applicationStatus'],'future_only')
        self.assertNotIn('second-secret',json.dumps(history))
        self.assertEqual(self.panel.state.route(selected['runtimeModelId'],'admin')['modelId'],'second-model')

    async def test_real_validation_api_is_deduplicated_and_keeps_discovery_separate(self):
        await self.login()
        upstream=ProbeServer()
        app=web.Application();app.router.add_post('/v1/responses',upstream.response)
        server=TestServer(app);await server.start_server()
        try:
            self.panel.state.put('provider','probe',dict(protocol='openai_compatible',baseUrl=str(server.make_url('/v1')),trustedLocalEndpoint=True),secret='probe-key',create=True)
            draft=dict(providerId='probe',modelId='model',harnessId='codex',reasoningEffort='low',requestId='same-request-001')
            r,value=await self.mutate('POST','/model-validations',draft)
            self.assertEqual(r.status,202)
            await asyncio.gather(*list(self.panel.jobs))
            r=await self.client.get('/admin/api/v1/model-validations/'+value['id'])
            complete=await r.json()
            self.assertEqual(complete['status'],'passed')
            self.assertEqual(complete['level'],'provider_endpoint')
            self.assertEqual(complete['executorStatus'],'not_verified')
            r,again=await self.mutate('POST','/model-validations',draft)
            self.assertEqual(again['id'],value['id']);self.assertEqual(len(upstream.calls),4)
            r,conflict=await self.mutate('POST','/model-validations',{**draft,'modelId':'other'})
            self.assertEqual(r.status,409)
            original=self.panel.state.get('provider','probe')
            self.panel.state.put('provider','probe',original,secret='rotated-key')
            # Successful old observation cannot validate different credentials.
            result=self.panel.validate_profile(draft,probe_only=True)
            self.assertIsNone(result['validation'])
        finally:
            await server.close()


if __name__=='__main__':unittest.main()
