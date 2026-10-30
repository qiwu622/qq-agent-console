"""Explicit configuration and first-install defaults; no machine-specific IDs."""
import ipaddress
import json
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from .onebot import identifier
from infra.admin_panel.local_auth import password_record


def write_private(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.' + secrets.token_hex(6) + '.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def validate_endpoint(url, schemes, *, local_plain=True):
    p = urlsplit(url)
    if p.scheme not in schemes or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ValueError('Endpoint must have a supported scheme and no embedded credentials/query')
    if local_plain and p.scheme in ('http', 'ws'):
        try: local = ipaddress.ip_address(p.hostname).is_loopback
        except ValueError: local = p.hostname == 'localhost'
        if not local: raise ValueError('Remote endpoints require TLS or a loopback SSH tunnel')
    return url.rstrip('/')


def load(path):
    config = json.loads(Path(path).read_text(encoding='utf-8'))
    onebot = config['onebot']
    validate_endpoint(onebot['url'], ('ws', 'wss'))
    identifier(onebot['selfId'])
    if len(onebot.get('token', '')) < 16: raise ValueError('OneBot access token must contain at least 16 characters')
    if not 1 <= float(onebot.get('actionTimeout',20)) <= 60: raise ValueError('Invalid OneBot action timeout')
    panel = json.loads(Path(config['panelConfig']).read_text(encoding='utf-8'))
    bridge = json.loads(Path(config['bridgeConfig']).read_text(encoding='utf-8'))
    identifier(bridge['server_admin_qq'])
    if Path(panel['bridgeDb']).resolve() != (Path(bridge['data_dir'])/'bridge.db').resolve():
        raise ValueError('Panel and engine must use the same ledger')
    if Path(panel['bridgeConfig']).resolve() != Path(config['bridgeConfig']).resolve():
        raise ValueError('Panel and engine must use the same configuration')
    if not Path(panel['bridgeDb']).is_file() or not (Path(panel['stateDir'])/'vault.key').is_file():
        raise ValueError('Instance ledger or encryption key is missing; restore it before starting')
    if not 1 <= int(panel.get('port',6193)) <= 65535: raise ValueError('Invalid panel port')
    validate_endpoint(panel['origin'], ('http', 'https'))
    if urlsplit(panel['origin']).path not in ('','/'): raise ValueError('Panel origin cannot include a URL path')
    if panel.get('authMode') != 'local' or not panel.get('localAdmin'): raise ValueError('Local administrator is not configured')
    if panel['origin'].startswith('https:') and panel.get('secureCookies') is False:
        raise ValueError('HTTPS deployment requires secure cookies')
    return config


def initialize(directory, *, admin_qq, bot_qq, onebot_url, onebot_token, username, password,
               origin, api_base, api_key, model, harness='deepseek-harness', source_root=None):
    directory = Path(directory).resolve()
    if directory.exists() and any(directory.iterdir()):
        raise ValueError('Initialization requires an empty directory; existing data will not be overwritten')
    identifier(admin_qq); identifier(bot_qq)
    validate_endpoint(onebot_url, ('ws','wss'))
    validate_endpoint(origin, ('http','https'))
    validate_endpoint(api_base, ('http','https'))
    if len(onebot_token) < 16 or not api_key or not model.strip(): raise ValueError('Credentials and model ID are required')
    if harness not in ('claude-code','deepseek-harness'): raise ValueError('Unsupported native harness')
    admin = password_record(username,password)
    root = Path(source_root or Path(__file__).resolve().parents[2])
    data = directory/'data'
    data.mkdir(parents=True, mode=0o700)
    directory.chmod(0o700)
    state_dir = data/'admin-panel'
    bridge_path, panel_path = directory/'bridge.json', directory/'panel.json'
    bridge = dict(enabled=True, data_dir=str(data), server_admin_qq=str(admin_qq),
        public_hapi_endpoint='', hapi_endpoint='', access_token='', public_access_token='',
        context_listen_host='127.0.0.1', context_listen_port=6190,
        context_server_endpoint='unix:///run/qq-context/context.sock',
        desktop_codex_endpoint='', desktop_codex_token='', admin_projects=[],
        auto_approve_admin=False, auto_approve_public=False,
        group_live_inbox=True, private_live_inbox=True, conversation_memory_enabled=True,
        max_file_mb=100, model=model, reasoning_effort='high',
        persona='你是 QQ 助手。自然接话，执行中及时回应补充；以工具回执为准，不把过程回复当成完成。')
    panel = dict(stateDir=str(state_dir), bridgeDb=str(data/'bridge.db'), bridgeConfig=str(bridge_path),
        origin=origin.rstrip('/'), authMode='local',localAdmin=admin, secureCookies=origin.startswith('https:'),
        nativeProviderId='', nativeHarnesses=[harness], runtimeEnabled=True, port=6193,
        frontendDir=str(root/'web/admin/dist'),
        health={'bridgeUrl':'http://127.0.0.1:6190','expectedAccount':str(bot_qq)})
    write_private(bridge_path, bridge)
    write_private(panel_path, panel)
    from plugin.astrbot_plugin_codex_qq_bridge.store import BridgeStore
    from infra.admin_panel.state import PanelState, now_iso
    BridgeStore(str(data/'bridge.db'))
    state = PanelState(str(state_dir), str(data/'bridge.db'))
    protocol = 'anthropic' if harness == 'claude-code' else 'openai_compatible'
    state.put('provider','default',dict(label='我的模型接口', protocol=protocol, baseUrl=api_base.rstrip('/'),
        websiteUrl='', credentialRef='vault:default', credentialStatus='untested',discoveredModelsCount=0,
        isDefault=True, createdAt=now_iso(),trustedLocalEndpoint=api_base.startswith('http:')), secret=api_key,create=True)
    for scope in ('admin','public'):
        state.put('profile',scope,dict(label='管理员私聊' if scope=='admin' else '群聊与普通私聊', scope=scope,
            providerId='default', modelId=model,harnessId=harness,enableReasoning=True,reasoningEffort='high',
            configuredDefault=True,applicationStatus='future_only'), create=True)
    broker_token = secrets.token_urlsafe(32)
    write_private(state_dir/'native-connection.json',dict(endpoint='http://127.0.0.1:6194', token=broker_token))
    write_private(state_dir/'health-connection.json',dict(platformId='onebot',token=secrets.token_urlsafe(32)))
    write_private(directory/'native.json',dict(host='127.0.0.1',port=6194,token=broker_token,
        stateDir=str(state_dir),bridgeDb=str(data/'bridge.db'),bridgeConfig=str(bridge_path),jobsDir=str(data/'native-jobs'),
        claude='/usr/bin/claude',node='/usr/bin/node',dsh='/opt/qq-native/node_modules/@deepseek-ai/dsh/lib/bin.js',
        mcp=str(root/'infra/qq-context-mcp.py'),contextSocket='/run/qq-context/context.sock',verifiedImageModels={}))
    config = dict(bridgeConfig=str(bridge_path), panelConfig=str(panel_path),onebot=dict(
        url=onebot_url,token=onebot_token,selfId=str(bot_qq),platformId='onebot'))
    write_private(directory/'standalone.json',config)
    return directory/'standalone.json'
