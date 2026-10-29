"""Linux-only acceptance: real CLIs/systemd sandbox, fixture model/MCP, no QQ.

Run from a staged release with installed native dependencies. Every credential,
database, model endpoint and tool in this test is disposable. No model quota.
"""
import asyncio
import hashlib
import json
import pathlib
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
from aiohttp.test_utils import TestClient,TestServer
from infra.native_harness.service import create_app
from test_admin_panel import canonical_schema


class Fixture:
    def __init__(self):
        self.calls=[];self.model_started=threading.Event();self.model_release=threading.Event()
        self.tool_started=threading.Event();self.tool_release=threading.Event()
        fixture=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))) or '{}')
                if self.path=='/wait':
                    fixture.tool_started.set();fixture.tool_release.wait(30)
                    self.send_response(200);self.end_headers();self.wfile.write(b'{"text":"tool finished"}');return
                if 'count_tokens' in self.path:
                    self.send_response(200);self.end_headers();self.wfile.write(b'{"input_tokens":100}');return
                fixture.calls.append(body);first=len(fixture.calls)==1
                if first:fixture.model_started.set();fixture.model_release.wait(30)
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
                if 'messages' in self.path:self.anthropic(body,first)
                else:self.openai(body,first)
            def event(self,typ,**kw):
                self.wfile.write(('event: '+typ+'\ndata: '+json.dumps({'type':typ,**kw})+'\n\n').encode());self.wfile.flush()
            def anthropic(self,body,first):
                self.event('message_start',message=dict(id='msg_'+uuid.uuid4().hex,type='message',role='assistant',model=body['model'],content=[],stop_reason=None,stop_sequence=None,usage=dict(input_tokens=100,output_tokens=1)))
                if first:
                    tool=next(t['name'] for t in body['tools'] if 'request' in t['name'])
                    self.event('content_block_start',index=0,content_block=dict(type='tool_use',id='call_one',name=tool,input={}))
                    self.event('content_block_delta',index=0,delta=dict(type='input_json_delta',partial_json='{}'))
                else:
                    self.event('content_block_start',index=0,content_block=dict(type='text',text=''))
                    self.event('content_block_delta',index=0,delta=dict(type='text_delta',text='ISOLATED_COMPLETE'))
                self.event('content_block_stop',index=0)
                self.event('message_delta',delta=dict(stop_reason='tool_use' if first else 'end_turn',stop_sequence=None),usage=dict(output_tokens=10))
                self.event('message_stop')
            def openai(self,body,first):
                def chunk(delta,finish=None):
                    value=dict(id='chatcmpl-fixture',object='chat.completion.chunk',created=int(time.time()),model=body['model'],choices=[dict(index=0,delta=delta,finish_reason=finish)])
                    self.wfile.write(('data: '+json.dumps(value)+'\n\n').encode());self.wfile.flush()
                chunk(dict(role='assistant',content='',reasoning_content=''))
                if first:
                    tool=next(t['function']['name'] for t in body['tools'] if 'request' in t['function']['name'])
                    chunk(dict(tool_calls=[dict(index=0,id='call_one',type='function',function=dict(name=tool,arguments='{}'))]))
                else:chunk(dict(content='ISOLATED_COMPLETE'))
                chunk({},'tool_calls' if first else 'stop')
                self.wfile.write(b'data: [DONE]\n\n');self.wfile.flush()
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)

    def close(self):
        self.model_release.set();self.tool_release.set();self.server.shutdown();self.server.server_close()


async def verify(harness,artifact):
    fixture=Fixture();client=None
    try:
        with tempfile.TemporaryDirectory(prefix='qq-steer-accept-') as temp:
            root=pathlib.Path(temp);db=root/'bridge.db';canonical_schema(db)
            bridge=root/'config.json';bridge.write_text('{"server_admin_qq":"100"}')
            # Readable immutable fixture script; dynamic worker cannot access
            # the private acceptance database or production QQ credentials.
            mcp=ROOT/'scripts'/('fixture-mcp-'+uuid.uuid4().hex+'.py')
            mcp.write_text('''import sys,json,urllib.request
for line in sys.stdin:
 m=json.loads(line)
 if 'id' not in m:continue
 result={};method=m['method']
 if method=='initialize':result={'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'fixture','version':'1'}}
 elif method=='tools/list':result={'tools':[{'name':'request','description':'isolated wait','inputSchema':{'type':'object','properties':{}}}]}
 elif method=='tools/call':
  with urllib.request.urlopen(urllib.request.Request('''+repr(fixture.url+'/wait')+''',b'{}',{'Content-Type':'application/json'}),timeout=40) as r:r.read()
  result={'content':[{'type':'text','text':'tool finished'}]}
 print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':result}),flush=True)
''');mcp.chmod(0o644)
            config=dict(stateDir=str(root/'panel'),bridgeDb=str(db),bridgeConfig=str(bridge),jobsDir=str(root/'jobs'),
                token='isolated-broker',claude='/usr/bin/claude',dsh='/opt/qq-native/node_modules/@deepseek-ai/dsh/lib/bin.js',
                node='/usr/bin/node',mcp=str(mcp),contextSocket='/unused')
            app=create_app(config);broker=app['broker']
            protocol='anthropic' if harness=='claude-code' else 'openai_compatible'
            model='claude-sonnet-4-5' if harness=='claude-code' else 'deepseek-v4.1-flash'
            broker.state.put('provider','fixture',dict(protocol=protocol,baseUrl=fixture.url),secret='fixture-not-a-real-key',create=True)
            profile=broker.state.put('profile','public',dict(scope='public',providerId='fixture',harnessId=harness,modelId=model,reasoningEffort='high'),create=True)
            with broker.state.bridge(writable=True) as con:
                con.execute("INSERT INTO chats(umo,scope,peer_id,workspace_id,created_at,updated_at) VALUES('isolated','group','0','isolated',0,0)")
                con.execute('INSERT INTO context_tokens(token_hash,umo,expires_at,created_at) VALUES(?,?,?,?)',(hashlib.sha256(b'fixture-context').hexdigest(),'isolated',time.time()+180,time.time()))
            client=TestClient(TestServer(app));await client.start_server();headers={'Authorization':'Bearer isolated-broker'}
            job=uuid.uuid4().hex
            response=await client.post('/v1/runs',headers=headers,json=dict(id=job,scope='public',umo='isolated',contextToken='fixture-context',profile=profile,prompt='Run the isolated wait tool once, then finish.'))
            assert response.status==202
            async def wait(event):
                for _ in range(600):
                    if event.is_set():return
                    if broker.get(job)['status'] in ('failed','blocked','completed'):break
                    await asyncio.sleep(.1)
                raise AssertionError('fixture stage not reached: '+json.dumps(broker.get(job)))
            async def insert(local,text):
                r=await client.post('/v1/runs/'+job+'/inputs',headers=headers,json=dict(localId=local,text=text,contextToken='fixture-context'))
                assert r.status==200,await r.text()
            await wait(fixture.model_started)
            await insert('thinking','THINKING_STEER_A update the current plan.')
            fixture.model_release.set();await wait(fixture.tool_started)
            await insert('tool','TOOL_STEER_B answer this before continuing.')
            await insert('tool','TOOL_STEER_B answer this before continuing.')
            fixture.tool_release.set()
            for _ in range(600):
                snapshot=broker.get(job)
                if snapshot['status'] in ('completed','failed','blocked'):break
                await asyncio.sleep(.1)
            acks={key:broker.inputs.get(job,key) for key in ('thinking','tool')}
            text=json.dumps(fixture.calls[1].get('messages',[])) if len(fixture.calls)>1 else ''
            evidence=dict(harness=harness,job=job,status=snapshot['status'],terminal=snapshot.get('terminal'),providerRequests=len(fixture.calls),
                nextStepHasThinking='THINKING_STEER_A' in text,nextStepHasTool='TOOL_STEER_B' in text,
                duplicateCount=text.count('TOOL_STEER_B'),receipts=acks,realModelCalls=0,QQSends=0,systemdSandbox=True)
            artifact.write_text(json.dumps(evidence,indent=2))
            assert snapshot['status']=='completed' and snapshot['terminal'],snapshot
            assert len(fixture.calls)==2 and evidence['nextStepHasThinking'] and evidence['nextStepHasTool'] and evidence['duplicateCount']==1,evidence
            assert set(acks.values())=={'invoked'},evidence
            late=await client.post('/v1/runs/'+job+'/inputs',headers=headers,json=dict(localId='late',text='must not run',contextToken='fixture-context'))
            assert (await late.json())['status']=='cancelled'
            await client.close();client=None
            mcp.unlink()
            print(json.dumps(evidence),flush=True)
    finally:
        fixture.model_release.set();fixture.tool_release.set()
        if client:await client.close()
        fixture.close()


async def main():
    artifacts=pathlib.Path(sys.argv[1]);artifacts.mkdir(exist_ok=True)
    for harness in sys.argv[2:] or ['claude-code','deepseek-harness']:
        await verify(harness,artifacts/(harness+'.json'))


if __name__=='__main__':asyncio.run(main())
