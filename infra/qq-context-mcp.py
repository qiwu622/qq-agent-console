#!/usr/bin/env python3
"""Stdio MCP adapter to the authenticated, window-scoped QQ Unix socket.

MCP tools execute in the runner, outside the shell's network namespace. This
adapter exposes no shell/filesystem commands and never holds a global QQ token.
"""
import base64
import hmac
import http.client
import json
import os
import socket
import sys
import urllib.parse

SOCKET=os.environ.get('QQ_CONTEXT_SOCKET','/run/qq-context/context.sock')
ENDPOINT=os.environ.get('QQ_CONTEXT_ENDPOINT','')
MAX_BYTES=100*1024*1024


def request(token,path,payload=None):
    class UnixConnection(http.client.HTTPConnection):
        def connect(self):
            self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
            self.sock.settimeout(125)
            self.sock.connect(SOCKET)
    if ENDPOINT:
        endpoint=urllib.parse.urlsplit(ENDPOINT)
        # PC runners reach the authenticated server only through their SSH
        # loopback forward. Never accept an arbitrary host from model input.
        if endpoint.scheme!='http' or endpoint.hostname not in ('127.0.0.1','localhost') or endpoint.path not in ('','/'):
            raise ValueError('QQ_CONTEXT_ENDPOINT must be a local SSH forward')
        conn=http.client.HTTPConnection(endpoint.hostname,endpoint.port,timeout=125)
    else:
        conn=UnixConnection('localhost',timeout=125)
    body=None if payload is None else json.dumps(payload,ensure_ascii=False).encode()
    headers={'Authorization':'Bearer '+token}
    if body is not None:headers['Content-Type']='application/json'
    try:
        conn.request('GET' if payload is None else 'POST',path,body,headers)
        response=conn.getresponse()
        raw=response.read(MAX_BYTES+1)
        if response.status>=400:
            raise RuntimeError(f'QQ context HTTP {response.status}: '+raw[:1500].decode('utf8','replace').replace(token,'[token]'))
        if len(raw)>MAX_BYTES:raise ValueError('QQ attachment exceeds 100 MiB')
        return raw,response.getheader('Content-Type','application/octet-stream').split(';')[0]
    finally:conn.close()


SCHEMA={'type':'object','properties':{
    'token':{'type':'string','description':'本次 QQ 请求的短期窗口令牌；不得输出'},
    'action':{'type':'string','enum':['tools','call','message','recent','attachment']},
    'tool_name':{'type':'string'},'arguments':{'type':'object'},
    'message_id':{'type':'string'},'attachment_id':{'type':'string'},
    'limit':{'type':'integer','minimum':1,'maximum':100},
    'offset':{'type':'integer','minimum':0,'description':'文件文本分页起点，续读使用上一页 nextOffset'}},
    'required':['token','action'],'additionalProperties':False}


def execute(args):
    if not isinstance(args,dict):raise ValueError('arguments must be an object')
    token=args.get('token','');action=args.get('action')
    if not isinstance(token,str) or not token or len(token)>200:raise ValueError('invalid scoped token')
    bound=os.environ.get('QQ_CONTEXT_BOUND_TOKEN')
    if bound and not hmac.compare_digest(token,bound):raise ValueError('token does not belong to this execution')
    quote=lambda s:urllib.parse.quote(str(s),safe='')
    payload=None
    if action=='tools':path='/v1/tools'
    elif action=='recent':path='/v1/recent?limit='+str(max(1,min(int(args.get('limit',30)),100)))
    elif action=='message':path='/v1/messages/'+quote(args['message_id'])
    elif action=='attachment':path='/v1/attachments/'+quote(args['attachment_id'])+'?view=content&offset='+str(max(0,int(args.get('offset',0))))
    elif action=='call':
        path='/v1/tools/'+quote(args['tool_name']);payload={'arguments':args.get('arguments',{})}
    else:raise ValueError('unsupported action')
    raw,mime=request(token,path,payload)
    if action=='attachment':
        if not mime.startswith('image/'):
            if mime!='application/json':raise ValueError('附件服务未提供文本分页；不能将二进制或截断内容当成已读')
            page=json.loads(raw)
            return {'content':[{'type':'text','text':json.dumps(page,ensure_ascii=False)}]}
        if os.environ.get('QQ_CONTEXT_ALLOW_IMAGES','1')!='1':
            raise ValueError('当前执行模型未验证图片能力，图片未送入模型；任务需保留为受阻')
        request(token,'/v1/attachment-receipts',{'attachment_ids':[args['attachment_id']]})
        return {'content':[{'type':'image','mimeType':mime,'data':base64.b64encode(raw).decode()}]}
    value=json.loads(raw)
    result=value.get('result',{}) if isinstance(value,dict) else {}
    content=[{'type':'text','text':json.dumps(value,ensure_ascii=False).replace(token,'[token]')}]
    for asset in result.get('image_attachments',[]):
        if os.environ.get('QQ_CONTEXT_ALLOW_IMAGES','1')!='1':
            raise ValueError('当前执行模型未验证图片能力，工具图片未送入模型')
        raw,mime=request(token,'/v1/attachments/'+quote(asset['id']))
        if not mime.startswith('image/'):raise ValueError('tool image has invalid content type')
        content.append({'type':'image','mimeType':mime,'data':base64.b64encode(raw).decode()})
    return {'content':content}


def handle(message):
    method=message.get('method')
    if method=='initialize':
        return {'protocolVersion':message.get('params',{}).get('protocolVersion','2024-11-05'),
                'capabilities':{'tools':{}},'serverInfo':{'name':'qq_context','version':'1.0.0'}}
    if method=='ping':return {}
    if method=='resources/list':return {'resources':[]}
    if method=='resources/templates/list':return {'resourceTemplates':[]}
    if method=='tools/list':return {'tools':[{'name':'request','description':'访问当前 QQ 窗口的消息、原生图片、收件箱、后续监听与受限工具。所有操作需要本轮窗口令牌。','inputSchema':SCHEMA}]}
    if method=='tools/call':
        params=message.get('params',{})
        if params.get('name')!='request':raise ValueError('unknown tool')
        try:return execute(params.get('arguments',{}))
        except Exception as exc:return {'isError':True,'content':[{'type':'text','text':str(exc)[:1800]}]}
    raise ValueError('unsupported method')


def main():
    for line in sys.stdin:
        try:
            message=json.loads(line)
            if 'id' not in message:continue
            try:response={'jsonrpc':'2.0','id':message['id'],'result':handle(message)}
            except Exception as exc:response={'jsonrpc':'2.0','id':message['id'],'error':{'code':-32601,'message':str(exc)}}
            print(json.dumps(response,ensure_ascii=False),flush=True)
        except Exception:
            print('qq-context-mcp: invalid input',file=sys.stderr,flush=True)


if __name__=='__main__':main()
