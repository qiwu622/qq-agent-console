"""Authenticated production API smoke test; never switches profiles or sends QQ."""
import json
from pathlib import Path
import urllib.request

from infra.admin_panel.state import PanelState

config=json.loads(Path('/etc/qq-agent-admin/config.json').read_text())
state=PanelState(config['stateDir'],config['bridgeDb'])
token,csrf=state.create_session('native-deployment-verification')

def request(path,payload=None):
    headers={'Cookie':'qq_panel_session='+token,'Origin':config['origin'],
             'X-CSRF-Token':csrf,'Content-Type':'application/json'}
    req=urllib.request.Request('http://127.0.0.1:6193/admin/api/v1/'+path,
        data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
    with urllib.request.urlopen(req,timeout=40) as response:return json.load(response)

try:
    harnesses=request('harnesses')['items']
    availability={h['id']:h['availability'] for h in harnesses}
    assert all(availability.get(h)=='ready' for h in ('codex','claude-code','deepseek-harness')),availability
    for provider,harness,model in [('native-claude-ark','claude-code','glm-5.3-flash'),('native-deepseek','deepseek-harness','deepseek-v4-pro')]:
        result=request('profiles/validate',dict(scope='public',providerId=provider,harnessId=harness,modelId=model,enableReasoning=True,reasoningEffort='high'))
        assert result['compatible'],result
    for path in ('tasks','conversations','profiles','providers'):
        request(path)
    print(json.dumps(dict(status='PASS',harnesses=availability,profileValidation=True,profilesChanged=False,qqMessagesSent=0)))
finally:state.logout(token)
