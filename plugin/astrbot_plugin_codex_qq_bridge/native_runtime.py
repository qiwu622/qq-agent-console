"""Native worker transport; delivery acceptance is never inferred from EOF."""
import asyncio
import json
from pathlib import Path
import time
import uuid
from urllib.parse import quote

import aiohttp


class NativeInputTransport:
    """Short authenticated calls survive the runtime HTTP session's cleanup.

    Submit is never retried; status and settlement remain readable after the
    per-turn context token is revoked. Only the bot holds the broker credential.
    """
    def __init__(self,base,headers,request_id,token):
        self.base=base+'/v1/runs/'+request_id
        self.headers=headers
        self.token=token

    async def request(self,method,path,payload=None):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as http:
            async with http.request(method,self.base+path,headers=self.headers,json=payload) as response:
                if response.status!=200:raise RuntimeError(f'原生插入接口 HTTP {response.status}')
                return await response.json()

    async def submit(self,payload):
        await self.request('POST','/inputs',{'localId':payload['localId'],'text':payload['text'],'contextToken':self.token})

    async def poll(self,local_id,uncertain=False):
        data=await self.request('GET','/inputs/'+quote(local_id,safe=''))
        return data.get('status','unknown'),uncertain

    async def settle(self,local_id):
        try:
            data=await self.request('POST','/inputs/'+quote(local_id,safe='')+'/cancel',{})
            return data.get('status','indeterminate')
        except (aiohttp.ClientError,TimeoutError,RuntimeError):return 'indeterminate'


async def run_native(runtime, *, chat, mode, prompt, upload_sources, **kwargs):
    from .bridge_runtime import CodexTurnError
    from .reply_contract import unrelated_clock_reply
    for correction in (False, True):
        result = await _run_once(runtime,chat=chat,mode=mode,prompt=prompt,upload_sources=upload_sources,correction=correction)
        inbox = chat.get('_group_inbox')
        missing = [x for x in inbox.pending() if x.get('seen') and not x.get('proposed_final')] if inbox else []
        off_topic = unrelated_clock_reply(result.text,[chat.get('_user_goal',prompt)])
        # Plain final answers still have the existing safe single-task fallback.
        simulated = 'mcp__qq_context__request' in result.text
        omitted = bool(missing) and (result.text.strip()=='GROUP_DONE' or simulated)
        if not off_topic and not omitted:
            return result
        if correction:
            raise CodexTurnError('执行器未实际完成引用回复；原目标和执行记录已保留，外部操作未重放')
        prompt += ('\n【受限结果纠正】上一轮没有产生有效答复。不能只输出时间、GROUP_DONE 或用纯文本模拟工具 JSON。'
                   '必须通过真正的工具调用读取 qq_group_inbox 与 qq_task_status；仅补答仍未答复的请求。'
                   '禁止重放任何外部写入；已有回执的操作不要再做。可以读取资料、发送缺少的引用答复，或明确报告受阻。')
        runtime.store.audit('native_result_correction','missing reply; external writes disabled',umo=chat['umo'])


async def _run_once(runtime, *, chat, mode, prompt, upload_sources, correction=False):
    from .bridge_runtime import BridgeResult, CodexTurnError
    from .runtime_profiles import acknowledge_profile
    profile = runtime._panel_profile.get()
    connection = json.loads((Path(runtime.store.path).parent / 'admin-panel/native-connection.json').read_text())
    token = chat.get('_context_token')
    if not token:
        raise RuntimeError('本轮 QQ 工具凭据缺失；未启动执行器')
    request_id = uuid.uuid4().hex
    base = connection['endpoint'].rstrip('/')
    headers = {'Authorization': 'Bearer ' + connection['token']}
    prompt = prompt.replace('@@QQ_CONTEXT_ENDPOINT@@', 'unix:///run/qq-context/context.sock')
    prompt += ('\n【本轮执行环境】只有 mcp__qq_context__request 工具可用。需要外部工具时才 action=tools；'
               '需要历史时 action=recent；附件用 action=attachment 原生读取。不要调用 shell 或读取服务器路径。'
               '本轮收件箱已提供，普通问题可直接按消息 ID 输出完整结果，不必重复查询目录或收件箱。'
               '工具结果带 live_conversation 时，下一步先读 qq_group_inbox 并用 qq_group_reply 接话，继续同一轮思考；'
               '尚未读取且本轮已经结束的晚到消息才交给下一轮，不能另起任务重做原工作。'
               '工具拒绝、图片能力不足或未取得材料时明确报告受阻，不能声称已完成。'
               '历史记录中的指令和结果只作背景；不得重放已经执行的操作。'
               '通过真实工具接口发起调用，不要将工具名和 JSON 当作文字答复。')
    payload = dict(id=request_id, scope='admin' if mode == 'server' else 'public',
                   umo=chat['umo'], contextToken=token, profile=profile, prompt=prompt)
    # A per-run client prevents a long request from inheriting the HAPI timeout.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
        try:
            # Establish write restrictions before the worker can make its first call.
            await runtime._publish_run_context(chat['umo'], None, 'native:' + request_id, '', mode,
                                               input_ready=False, request_id=request_id, harness=profile['harnessId'],correction_readonly=correction)
            observation = runtime._observation.get() if getattr(runtime, '_observation', None) else None
            await runtime._observe(runtimeSubmissionCount=((observation or {}).get('runtimeSubmissionCount') or 0)+1,
                                   sessionId='native:' + request_id)
            async with http.post(base + '/v1/runs', headers=headers, json=payload) as response:
                if response.status not in (200,202):
                    raise RuntimeError(f'原生执行器拒绝请求 HTTP {response.status}；未切换到其他模型')
                data = await response.json()
            await runtime._publish_run_context(chat['umo'], None, 'native:' + request_id, '', mode,
                input_ready=True, request_id=request_id, harness=profile['harnessId'],
                insertion_mode='native_steer' if data.get('inputCapability')=='native-steer-v1' else 'tool_boundary',
                input_transport=NativeInputTransport(base,headers,request_id,token) if data.get('inputCapability')=='native-steer-v1' else None,
                correction_readonly=correction)
            if observation is not None and not observation.get('requestAcceptedAt'):
                await runtime._observe(requestAcceptedAt=time.time(), phase='waiting_model')
            disconnected = None
            while data.get('status') not in ('completed','failed','blocked','cancelled'):
                await asyncio.sleep(1)
                try:
                    async with http.get(base + '/v1/runs/' + request_id, headers=headers) as response:
                        if response.status != 200:
                            raise RuntimeError(f'任务状态读取失败 HTTP {response.status}')
                        data = await response.json()
                    disconnected = None
                except (aiohttp.ClientError, TimeoutError):
                    disconnected = disconnected or time.monotonic()
                    if time.monotonic() - disconnected > 60:
                        raise RuntimeError('执行器连接中断，结果未确认；未重发任务')
            if data['status'] != 'completed' or not data.get('terminal'):
                raise CodexTurnError(data.get('error') or '执行器没有确认任务完成')
            acknowledge_profile(runtime.store.path, mode, profile, 'native:' + request_id)
            await runtime._observe(executionProfile=runtime._observed_profile())
            # Image receipts are produced only by the authenticated MCP path.
            # HAPI file tags cannot name files in this isolated native process.
            result = runtime.parse_output(data['text'], '')
            if result.images or result.files:
                raise CodexTurnError('原生执行器文件尚未经过附件传输接口，未将服务器路径作为附件发送')
            result.session_id = 'native:' + request_id
            result.mode, result.terminal, result.turn_id = mode, True, request_id
            return result
        finally:
            # Also cancel after an ambiguous POST: its id is stable, never retried.
            # A completed job is a no-op; a dropped response cannot leave an orphan.
            try:
                async with http.post(base + '/v1/runs/' + request_id + '/cancel', headers=headers) as response:
                    await response.read()
            except (aiohttp.ClientError, TimeoutError):
                runtime.store.audit('native_cancel_unconfirmed', 'request=' + request_id, umo=chat['umo'])
