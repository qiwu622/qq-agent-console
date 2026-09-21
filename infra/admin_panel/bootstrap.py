"""One-time server-local import. Never export credentials or dashboard passwords."""
import json
import os
import tomllib
from pathlib import Path

from .state import PanelState, now_iso


def initialize(config, codex_home='/root/.codex'):
    state=PanelState(config['stateDir'],config['bridgeDb'])
    settings=tomllib.loads((Path(codex_home)/'config.toml').read_text())
    selected=settings.get('model_provider','openai')
    upstream=settings.get('model_providers',{}).get(selected,{})
    auth_path=Path(codex_home)/'auth.json'
    auth=json.loads(auth_path.read_text()) if auth_path.exists() else {}
    key=upstream.get('experimental_bearer_token') or os.environ.get(upstream.get('env_key') or '', '') or auth.get('OPENAI_API_KEY') or ''
    pid='production-codex'
    config['nativeProviderId']=pid
    if not state.get('provider',pid,False):
        state.put('provider',pid,dict(label=upstream.get('name') or '当前 Codex 服务商',protocol='openai_compatible',baseUrl=upstream.get('base_url') or 'https://api.openai.com/v1',websiteUrl='',credentialRef='vault:'+pid,credentialStatus='untested' if key else 'missing',discoveredModelsCount=0,isDefault=True,createdAt=now_iso(),trustedLocalEndpoint=True),secret=key,create=True)
    bridge=json.loads(Path(config['bridgeConfig']).read_text())
    for scope,label in [('admin','管理员私聊默认'),('public','公共群聊默认')]:
        if not state.get('profile',scope,False):
            state.put('profile',scope,dict(label=label,scope=scope,providerId=pid,modelId=bridge.get('model') or settings.get('model',''),harnessId='codex',enableReasoning=True,reasoningEffort=bridge.get('reasoning_effort','max'),configuredDefault=True,applicationStatus='future_only'),create=True)
    return config
