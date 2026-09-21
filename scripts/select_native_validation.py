"""Change only the disposable validation profile, never a production default."""
import json
from pathlib import Path
import subprocess
import sys
from infra.admin_panel.state import PanelState

root=Path('/root/data/temp/native-validation')
state=PanelState(root/'admin-panel',root/'bridge.db')
harness=sys.argv[1]
assert harness in ('claude-code','deepseek-harness')
pid,model=('validation-claude','glm-5.3-flash') if harness=='claude-code' else ('validation-deepseek','deepseek-v4-pro')
for scope in ('admin','public'):
    old=state.get('profile',scope)
    state.put('profile',scope,{**old,'harnessId':harness,'providerId':pid,'modelId':model},expected=old['version'])
(root/'admin-panel/runtime-profiles.json').write_text(json.dumps(dict(nativeHarnesses=['claude-code','deepseek-harness'],profiles={p['scope']:p for p in state.list('profile')})))
cfg=json.loads((root/'config.json').read_text())
cfg['verifiedImageModels']={pid:[model]} if '--probe-images' in sys.argv else {}
(root/'config.json').write_text(json.dumps(cfg))
subprocess.run(['systemctl','restart','qq-native-validation'],check=True)
print(json.dumps(dict(harness=harness,model=model,isolatedImageProbe='--probe-images' in sys.argv,productionProfilesChanged=False)))
