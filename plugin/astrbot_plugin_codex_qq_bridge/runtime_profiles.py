"""Read an immutable per-turn model choice; credentials stay outside this file."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path


def read_profile(db_path, mode):
    if mode not in ('normal', 'server'):
        return {}
    path = Path(db_path).parent / 'admin-panel' / 'runtime-profiles.json'
    if not path.exists():
        return {}
    document = json.loads(path.read_text(encoding='utf-8'))
    value = document.get('profiles', {}).get('public' if mode == 'normal' else 'admin', {})
    if not value:
        return {}
    harness = value.get('harnessId')
    relay_ok = bool(document.get('providerRelayEnabled') and re.fullmatch(r'qqroute_[a-f0-9]{32}', str(value.get('runtimeModelId', ''))))
    codex_ok = harness == 'codex' and (relay_ok or not document.get('providerRelayEnabled') and value.get('providerId') == document.get('nativeProviderId'))
    native_ok = harness in ('claude-code', 'deepseek-harness') and harness in document.get('nativeHarnesses', [])
    if not (codex_ok or native_ok):
        raise RuntimeError('管理面板配置与当前执行器适配器不匹配，未降级到其他模型')
    if not isinstance(value.get('modelId'), str) or not value['modelId']:
        raise RuntimeError('管理面板模型配置无效')
    profile = dict(value)
    # Worker eligibility is deployment policy, never a user-editable profile
    # field. A route alias only works on runners connected to that scope's relay.
    profile.pop('eligibleMachineNames', None)
    if codex_ok and relay_ok:
        scope = 'public' if mode == 'normal' else 'admin'
        policy = document.get('providerRelayMachines', {'admin': ['server-admin'], 'public': ['qq-public']})
        names = policy.get(scope) if isinstance(policy, dict) else None
        if (not isinstance(names, list) or not names
                or any(not isinstance(name, str) or not name.strip() for name in names)):
            raise RuntimeError(f'{scope} 模型中继运行器配置无效，未回退到其他机器')
        profile['eligibleMachineNames'] = list(dict.fromkeys(name.strip() for name in names))
    return profile


def acknowledge_profile(db_path, mode, profile, session_id, *, session_detail=None):
    if not profile:
        return
    directory = Path(db_path).parent / 'admin-panel'
    scope = 'public' if mode == 'normal' else 'admin'
    target = directory / ('applied-' + scope + '.json')
    temporary = target.with_suffix('.tmp')
    metadata = (session_detail or {}).get('metadata') or {}
    temporary.write_text(json.dumps(dict(profileVersion=profile['version'], modelId=profile['modelId'], harnessId=profile['harnessId'], providerId=profile.get('providerId'), runtimeModelId=profile.get('runtimeModelId'), sessionId=session_id,
                                        machineId=metadata.get('machineId'), machineHost=metadata.get('host'), appliedAt=time.time())), encoding='utf-8')
    temporary.chmod(0o600)
    os.replace(temporary, target)
