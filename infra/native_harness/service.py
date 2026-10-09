"""Authenticated job broker; never executes a CLI with the broker's UID.

Only the bot possesses the service credential. Each request must additionally
possess an active token for the same QQ window and the current lane profile.
Queued/running jobs become blocked on restart and are never replayed.
"""
import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
from contextlib import contextmanager

from aiohttp import web
from infra.admin_panel.state import PanelState
from infra.admin_panel.model_validation import latest_validation


TERMINAL = {'completed', 'failed', 'blocked', 'cancelled'}


def terminal(event, harness, model):
    if event.get('type') != 'result':
        return None
    if event.get('is_error') or event.get('subtype') != 'success':
        raise RuntimeError('执行器报告本轮失败，未重放工具操作')
    text = event.get('result')
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError('执行器结束但没有有效结果')
    observed = event.get('model') if harness == 'deepseek-harness' else None
    if harness == 'claude-code':
        models = list((event.get('modelUsage') or {}).keys())
        if model in models:
            observed = model
    if observed != model:
        raise RuntimeError('执行器没有确认所选模型，未标记任务完成')
    return dict(text=text, sessionId=str(event.get('session_id', '')), modelId=observed, terminal=True)


class Broker:
    def __init__(self, config):
        self.config = config
        self.state = PanelState(config['stateDir'], config['bridgeDb'])
        self.directory = Path(config['jobsDir'])
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.gates = {scope: asyncio.Semaphore(1) for scope in ('admin', 'public')}
        self.tasks = {}
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, fingerprint TEXT, scope TEXT, umo TEXT, state TEXT, body TEXT, updated REAL)')
            self.known_jobs = {r[0] for r in db.execute('SELECT id FROM jobs')}
            db.execute("UPDATE jobs SET state='blocked',body=?,updated=? WHERE state IN ('queued','running')",
                       (json.dumps({'error': '执行服务重启；旧操作未重放，请核对任务记录'}), time.time()))

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.directory / 'jobs.db', timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, job_id):
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise web.HTTPNotFound()
        return dict(id=row['id'], status=row['state'], updated=row['updated'], **json.loads(row['body']))

    def save(self, job_id, status, body):
        with self.db() as db:
            db.execute('UPDATE jobs SET state=?,body=?,updated=? WHERE id=?',
                       (status, json.dumps(body, ensure_ascii=False), time.time(), job_id))

    def validate(self, draft):
        if not re.fullmatch(r'[a-f0-9]{32}', draft.get('id', '')):
            raise web.HTTPBadRequest(text='invalid request id')
        scope = draft.get('scope')
        if scope not in self.gates:
            raise web.HTTPBadRequest(text='invalid scope')
        token = draft.get('contextToken', '')
        if not isinstance(token, str) or not 1 <= len(token) <= 200:
            raise web.HTTPForbidden(text='invalid context token')
        with self.state.bridge() as db:
            row = db.execute('SELECT umo FROM context_tokens WHERE token_hash=? AND expires_at>=?',
                             (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
            if not row or row['umo'] != draft.get('umo'):
                raise web.HTTPForbidden(text='context scope mismatch')
            chat = db.execute('SELECT * FROM chats WHERE umo=?', (row['umo'],)).fetchone()
        bridge = json.loads(Path(self.config['bridgeConfig']).read_text())
        admins = {str(bridge.get('server_admin_qq', ''))}
        if scope == 'admin' and (not chat or chat['scope'] != 'private' or str(chat['peer_id']) not in admins):
            raise web.HTTPForbidden(text='administrator private window required')
        profile = next((p for p in self.state.list('profile') if p['scope'] == scope), None)
        requested = draft.get('profile', {})
        keys = ('version', 'providerId', 'harnessId', 'modelId', 'reasoningEffort', 'enableReasoning')
        if not profile or any(profile.get(k) != requested.get(k) for k in keys):
            raise web.HTTPConflict(text='profile changed before execution; submit a new turn')
        if profile['harnessId'] not in ('claude-code', 'deepseek-harness'):
            raise web.HTTPBadRequest(text='unsupported harness')
        provider = self.state.get('provider', profile['providerId'])
        protocol = 'anthropic' if profile['harnessId'] == 'claude-code' else 'openai_compatible'
        if provider['protocol'] != protocol:
            raise web.HTTPBadRequest(text='provider protocol mismatch')
        prompt = draft.get('prompt')
        if not isinstance(prompt, str) or not 1 <= len(prompt) <= 250000:
            raise web.HTTPBadRequest(text='invalid prompt')
        return profile, provider

    async def submit(self, request):
        draft = await request.json()
        profile, provider = self.validate(draft)
        # Exclude the renewable capability from idempotency identity.
        fingerprint = hashlib.sha256(json.dumps({k:v for k,v in draft.items() if k != 'contextToken'}, sort_keys=True).encode()).hexdigest()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT fingerprint FROM jobs WHERE id=?', (draft['id'],)).fetchone()
            if previous:
                if previous['fingerprint'] != fingerprint:
                    raise web.HTTPConflict(text='request id reused with different input')
                return web.json_response(self.get(draft['id']))
            if db.execute("SELECT count(*) FROM jobs WHERE scope=? AND state IN ('queued','running')", (draft['scope'],)).fetchone()[0] >= 1:
                raise web.HTTPConflict(text='execution lane occupied')
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?)',
                       (draft['id'], fingerprint, draft['scope'], draft['umo'], 'queued', '{}', time.time()))
        validation = latest_validation(self.state, profile)
        supports_images = any(c.get('capability')=='images' and c.get('status')=='passed' for c in validation.get('checks',[])) if validation else profile['modelId'] in self.config.get('verifiedImageModels', {}).get(provider['id'], [])
        job = {**draft, 'apiKey': self.state.secret(provider['id']), 'baseUrl': provider['baseUrl'],
               'supportsImages': supports_images,
               **{k:self.config[k] for k in ('claude','dsh','node','mcp','contextSocket')}}
        self.tasks[draft['id']] = asyncio.create_task(self.execute(job))
        return web.json_response(self.get(draft['id']), status=202)

    def unit_args(self, job, credential):
        properties = ['DynamicUser=yes', 'SupplementaryGroups=qqcodex', 'PrivateTmp=yes', 'PrivateDevices=yes',
                      'ProtectSystem=strict', 'ProtectHome=yes', 'NoNewPrivileges=yes', 'ProtectKernelTunables=yes',
                      'ProtectKernelModules=yes', 'ProtectControlGroups=yes', 'RestrictSUIDSGID=yes',
                      'CapabilityBoundingSet=', 'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK',
                      'InaccessiblePaths=-/srv/qqcodex -/var/lib/docker -/run/docker.sock -/opt/1panel -/www',
                      'MemoryHigh=350M', 'MemoryMax=550M', 'TasksMax=80', 'RuntimeMaxSec=1800',
                      'TimeoutStopSec=10s', 'KillMode=control-group',
                      'UMask=0077']
        args = ['systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--unit=qq-native-' + job['id'],
                '--property=LoadCredential=job:' + str(credential)]
        args += ['--property=' + p for p in properties]
        return args + ['/usr/bin/python3', str(Path(__file__).with_name('launcher.py'))]

    async def execute(self, job):
        job_id = job['id']
        credential = self.directory / (job_id + '.json')
        process = None
        stderr_task = None
        result = None
        mcp_ready = False
        try:
            async with self.gates[job['scope']]:
                credential.write_text(json.dumps(job), encoding='utf8')
                credential.chmod(0o600)
                self.save(job_id, 'running', {})
                process = await asyncio.create_subprocess_exec(*self.unit_args(job, credential),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=2*1024*1024)
                async def collect_stderr():
                    output=bytearray()
                    while chunk:=await process.stderr.read(8192):
                        if len(output)<32768:output.extend(chunk[:32768-len(output)])
                        diagnostic=output.decode('utf8','replace')
                        for secret in (job['contextToken'],job['apiKey']):
                            if secret:diagnostic=diagnostic.replace(secret,'[redacted]')
                        log=self.directory/(job_id+'.diagnostic.log')
                        log.write_text(diagnostic,encoding='utf8');log.chmod(0o600)
                    return output.decode('utf8','replace')
                stderr_task=asyncio.create_task(collect_stderr())
                last = time.monotonic()
                startup_output = ''
                while True:
                    line = await asyncio.wait_for(process.stdout.readline(), timeout=max(1, 300-(time.monotonic()-last)))
                    if not line:
                        break
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        if len(startup_output)<32768:
                            startup_output += line.decode('utf8','replace')[:32768-len(startup_output)]
                            for secret in (job['contextToken'],job['apiKey']):
                                if secret:startup_output=startup_output.replace(secret,'[redacted]')
                            log=self.directory/(job_id+'.startup.log')
                            log.write_text(startup_output,encoding='utf8');log.chmod(0o600)
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get('type')=='system' and event.get('subtype')=='init':
                        mcp_ready=any(server.get('name')=='qq_context' and server.get('status')=='connected'
                                      for server in event.get('mcp_servers',[]))
                    candidate = terminal(event, job['profile']['harnessId'], job['profile']['modelId'])
                    if candidate:
                        result = candidate
                    if event.get('type') in ('assistant', 'user', 'result', 'qq_progress'):
                        last = time.monotonic()
                        self.save(job_id, 'running', {'progress': '执行器产生了新的工具或模型事件'})
                code = await process.wait()
                if code != 0 or not result:
                    raise RuntimeError('执行器退出或缺少终止事件；请检查模型协议、凭据和工具连接')
                if job['profile']['harnessId']=='claude-code' and not mcp_ready:
                    raise RuntimeError('Claude Code 未确认 QQ 工具连接；任务未完成')
                for secret in (job['contextToken'], job['apiKey']):
                    if secret:result['text']=result['text'].replace(secret,'[redacted]')
                self.save(job_id, 'completed', result)
        except asyncio.CancelledError:
            self.save(job_id, 'cancelled', {'error': '任务已取消；已执行操作未重放'})
        except TimeoutError:
            self.save(job_id, 'blocked', {'error': '连续五分钟未收到有效执行进展，已停止并保留任务'})
        except Exception as exc:
            # Avoid forwarding CLI stderr, provider responses or credentials.
            message = str(exc) if isinstance(exc, RuntimeError) else '执行器启动失败；任务未完成'
            self.save(job_id, 'failed', {'error': message})
        finally:
            # systemd-run is only the client. Its exit does not prove the
            # transient unit (and its inherited stdout/stderr pipes) is gone.
            if process:
                stop = await asyncio.create_subprocess_exec('systemctl', 'stop', 'qq-native-' + job_id,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                try:await asyncio.wait_for(stop.wait(),15)
                except TimeoutError:
                    kill=await asyncio.create_subprocess_exec('systemctl','kill','--signal=KILL','qq-native-'+job_id,
                        stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
                    await kill.wait()
                try:await asyncio.wait_for(process.wait(),5)
                except TimeoutError:
                    process.kill();await process.wait()
            if stderr_task:
                try:diagnostic=await asyncio.wait_for(stderr_task,5)
                except TimeoutError:diagnostic='stderr channel did not close after cancellation'
                for secret in (job['contextToken'],job['apiKey']):
                    if secret:diagnostic=diagnostic.replace(secret,'[redacted]')
                if diagnostic:
                    log=self.directory/(job_id+'.diagnostic.log')
                    log.write_text(diagnostic,encoding='utf8');log.chmod(0o600)
            credential.unlink(missing_ok=True)
            self.tasks.pop(job_id, None)

    async def status(self, request):
        return web.json_response(self.get(request.match_info['id']))

    async def cancel(self, request):
        job_id = request.match_info['id']
        snapshot = self.get(job_id)
        task = self.tasks.get(job_id)
        if task and snapshot['status'] not in TERMINAL:
            task.cancel()
            await task
        return web.json_response(self.get(job_id))

    async def health(self, request):
        ready = {}
        for harness, key in [('claude-code','claude'), ('deepseek-harness','dsh')]:
            ready[harness] = bool(Path(self.config[key]).is_file() and Path(self.config['mcp']).is_file())
        return web.json_response({'ok': True, 'harnesses': ready, 'capabilities': ['chat','tools','followups']})


def create_app(config):
    broker = Broker(config)
    @web.middleware
    async def auth(request, handler):
        expected = 'Bearer ' + config['token']
        if not hmac.compare_digest(request.headers.get('Authorization', ''), expected):
            raise web.HTTPUnauthorized()
        return await handler(request)
    app = web.Application(middlewares=[auth], client_max_size=1024*1024)
    app['broker'] = broker
    app.router.add_get('/health', broker.health)
    app.router.add_post('/v1/runs', broker.submit)
    app.router.add_get('/v1/runs/{id}', broker.status)
    app.router.add_post('/v1/runs/{id}/cancel', broker.cancel)
    async def start(app):
        if not broker.known_jobs:return
        process=await asyncio.create_subprocess_exec('systemctl','list-units','--all','--plain','--no-legend','qq-native-*.service',
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        output,_=await process.communicate()
        active_ids=set(re.findall(r'qq-native-([a-f0-9]{32})\.service',output.decode()))
        for job_id in broker.known_jobs & active_ids:
            if re.fullmatch(r'[a-f0-9]{32}', job_id):
                process = await asyncio.create_subprocess_exec('systemctl','stop','qq-native-'+job_id,
                    stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
                await process.wait()
                (broker.directory / (job_id+'.json')).unlink(missing_ok=True)
    app.on_startup.append(start)
    async def close(app):
        tasks = list(broker.tasks.values())
        for job_id, task in list(broker.tasks.items()):
            if broker.get(job_id)['status'] not in TERMINAL:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    app.on_cleanup.append(close)
    return app


if __name__ == '__main__':
    config = json.loads(Path(os.environ.get('QQ_NATIVE_CONFIG', '/etc/qq-agent-native/config.json')).read_text())
    web.run_app(create_app(config), host=config['host'], port=config.get('port',6194), access_log=None, print=None)
