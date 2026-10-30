"""Package a committed standalone runtime plus the already built panel.

No instance configuration, databases, operator history or model credentials.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    output=Path(args.output).resolve()
    if output.exists():parser.error('Output already exists')
    for command in (['diff','--quiet'],['diff','--cached','--quiet']):
        if subprocess.run(['git',*command],cwd=root).returncode:parser.error('Commit the reviewed source before packaging')
    commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip()
    tracked=subprocess.check_output(['git','ls-files','-z'],cwd=root).decode('utf-8').split('\0')
    prefixes=('plugin/','infra/','reference/astrbot_plugin_hapi_connector/','deploy/standalone/')
    documents={'README.md','README.zh-CN.md','THIRD_PARTY_NOTICES.md','requirements.txt','docs/standalone.md',
        'docs/adr/0003-optional-astrbot-host.md','tests/test_standalone.py'}
    paths=[Path(p) for p in tracked if p and (p.startswith(prefixes) or p in documents)]
    frontend=root/'web/admin/dist'
    if not (frontend/'index.html').is_file():parser.error('Build web/admin before packaging')
    paths.extend(p.relative_to(root) for p in frontend.rglob('*') if p.is_file())
    manifest=dict(sourceCommit=commit,kind='standalone-preview',files={})
    output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'x',compression=zipfile.ZIP_DEFLATED) as archive:
        for relative in sorted(set(paths)):
            raw=(root/relative).read_bytes()
            if 'data' in relative.parts or relative.suffix in ('.db','.pem','.key'):
                raise ValueError('Runtime data cannot enter the release package')
            name=relative.as_posix()
            manifest['files'][name]=hashlib.sha256(raw).hexdigest()
            archive.writestr(name,raw)
        archive.writestr('release-manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
    print(json.dumps(dict(output=str(output),sourceCommit=commit,files=len(paths),sha256=hashlib.sha256(output.read_bytes()).hexdigest()),ensure_ascii=False))


if __name__=='__main__':main()
