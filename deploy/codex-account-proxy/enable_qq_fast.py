#!/usr/bin/env python3
"""Set native QQ Codex Fast defaults under an already-owned deployment lease.

  enable_qq_fast.py apply --lease-owner OWNER
  enable_qq_fast.py rollback BACKUP_PATH --lease-owner OWNER

The caller renews/releases its lease. This script never calls a model, restarts a
service, changes CODEX_HOME, or edits model/reasoning/permission configuration.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time
import tomllib


PATHS=(Path('/root/.codex/qq-opencode/config.toml'),
       Path('/home/qqcodex/.codex/qq-opencode/config.toml'))
LEASE=Path('/root/data/plugin_data/astrbot_plugin_codex_qq_bridge/admin-panel/deployment-lease.json')
BACKUPS=Path('/root/qq-official-backups')
PREFIX='qq-native-fast-'


class Failure(Exception):
    """Contains only a fixed safe error code."""


def require_lease(owner):
    now=time.time()
    if not re.fullmatch(r'[a-f0-9]{32}',owner) or LEASE.stat().st_size>4096:
        raise Failure('invalid_lease')
    lease=json.loads(LEASE.read_text())
    issued,expiry=lease.get('issuedAt',LEASE.stat().st_mtime),lease.get('expiresAt')
    if (lease.get('owner')!=owner or not isinstance(issued,(int,float)) or isinstance(issued,bool)
            or not isinstance(expiry,(int,float)) or isinstance(expiry,bool)
            or not issued<=now+5 or not now<expiry<=now+600 or not 0<expiry-issued<=600):
        raise Failure('lease_not_owned_or_expired')


def digest(content):
    return hashlib.sha256(content).hexdigest()


def atomic(path,content,mode=0o600,uid=0,gid=0):
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(content);stream.flush();os.fsync(stream.fileno())
            os.fchown(stream.fileno(),uid,gid);os.fchmod(stream.fileno(),mode)
        os.replace(name,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(name):os.unlink(name)


def set_key(text,section,key,literal):
    newline='\r\n' if '\r\n' in text else '\n'
    headers=list(re.finditer(r'(?m)^[ \t]*\[[^\r\n]*\](?:[ \t]*#[^\r\n]*)?[ \t]*(?:\r?\n|$)',text))
    if section is None:
        start,end=0,headers[0].start() if headers else len(text)
    else:
        header=next((h for h in headers if re.match(r'^[ \t]*\[[ \t]*'+re.escape(section)+r'[ \t]*\]',h.group())),None)
        if header is None:
            return text.rstrip('\r\n')+newline+newline+'['+section+']'+newline+key+' = '+literal+newline
        start=header.end();end=next((h.start() for h in headers if h.start()>=start),len(text))
        if start and text[start-1] not in '\r\n':
            text=text[:start]+newline+text[start:];start+=len(newline);end+=len(newline)
    block=text[start:end]
    pattern=r'(?m)^[ \t]*'+re.escape(key)+r'[ \t]*=[^\r\n]*'
    if re.search(pattern,block):block=re.sub(pattern,key+' = '+literal,block,count=1)
    else:block=key+' = '+literal+newline+block
    return text[:start]+block+text[end:]


def transformed(content):
    text=content.decode('utf-8');before=tomllib.loads(text)
    expected=copy.deepcopy(before)
    expected['service_tier']='fast'
    expected.setdefault('features',{})['fast_mode']=True
    result=set_key(set_key(text,None,'service_tier','"fast"'),'features','fast_mode','true').encode()
    # Fail before writing if a novel TOML layout was not handled safely. The
    # full semantic comparison protects every provider/permission/other setting.
    if tomllib.loads(result.decode())!=expected:
        raise Failure('unexpected_toml_semantic_change')
    return result


def validated_backup(folder):
    folder=Path(folder)
    if folder.is_symlink():raise Failure('invalid_backup_path')
    folder=folder.resolve()
    if folder.parent!=BACKUPS.resolve() or not folder.name.startswith(PREFIX):
        raise Failure('invalid_backup_path')
    records=json.loads((folder/'manifest.json').read_text())
    if [r['path'] for r in records]!=[str(p) for p in PATHS]:
        raise Failure('unexpected_backup_targets')
    for index,record in enumerate(records):
        if record['saved']!=str(index)+'.toml':raise Failure('invalid_backup_filename')
        saved=folder/record['saved']
        if saved.is_symlink() or digest(saved.read_bytes())!=record['beforeSha256']:
            raise Failure('backup_digest_mismatch')
    return folder,records


def rollback(folder,owner):
    require_lease(owner);folder,records=validated_backup(folder)
    # Preflight BOTH files before restoring either; never overwrite later edits.
    for path,record in zip(PATHS,records):
        current=path.stat()
        if (path.is_symlink() or digest(path.read_bytes()) not in (record['afterSha256'],record['beforeSha256'])
                or stat.S_IMODE(current.st_mode)!=record['mode'] or current.st_uid!=record['uid'] or current.st_gid!=record['gid']):
            raise Failure('config_changed_since_fast_update')
    for path,record in zip(PATHS,records):
        require_lease(owner)
        atomic(path,(folder/record['saved']).read_bytes(),record['mode'],record['uid'],record['gid'])
        current=path.stat()
        if (digest(path.read_bytes())!=record['beforeSha256'] or stat.S_IMODE(current.st_mode)!=record['mode']
                or current.st_uid!=record['uid'] or current.st_gid!=record['gid']):
            raise Failure('rollback_verification_failed')
    require_lease(owner)
    return folder


def apply(owner):
    require_lease(owner)
    prepared=[]
    for path in PATHS:
        if path.is_symlink() or not path.is_file():raise Failure('config_must_be_regular_file')
        current=path.stat();content=path.read_bytes();updated=transformed(content)
        prepared.append((path,current,content,updated))
    BACKUPS.mkdir(mode=0o700,exist_ok=True)
    folder=BACKUPS/(PREFIX+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'-'+secrets.token_hex(4))
    folder.mkdir(mode=0o700)
    records=[]
    for index,(path,current,content,updated) in enumerate(prepared):
        name=str(index)+'.toml';atomic(folder/name,content)
        records.append(dict(path=str(path),saved=name,uid=current.st_uid,gid=current.st_gid,
                            mode=stat.S_IMODE(current.st_mode),beforeSha256=digest(content),afterSha256=digest(updated)))
    atomic(folder/'manifest.json',json.dumps(records).encode())
    print(json.dumps(dict(stage='backup',backup=str(folder))),flush=True)
    try:
        for (path,current,content,updated),record in zip(prepared,records):
            require_lease(owner)
            if digest(path.read_bytes())!=record['beforeSha256']:raise Failure('config_changed_during_preflight')
            atomic(path,updated,record['mode'],record['uid'],record['gid'])
            checked=path.stat()
            if (path.read_bytes()!=updated or stat.S_IMODE(checked.st_mode)!=record['mode']
                    or checked.st_uid!=record['uid'] or checked.st_gid!=record['gid']):
                raise Failure('fast_config_verification_failed')
        require_lease(owner)
    except BaseException:
        try:
            rollback(folder,owner)
            print(json.dumps(dict(stage='rollback_verified',backup=str(folder))),flush=True)
        except BaseException:
            print(json.dumps(dict(stage='rollback_incomplete',backup=str(folder))),flush=True)
        raise
    return folder


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('apply','rollback'))
    parser.add_argument('backup',nargs='?')
    parser.add_argument('--lease-owner',required=True)
    args=parser.parse_args()
    if not hasattr(os,'geteuid') or os.geteuid()!=0:raise Failure('linux_root_required')
    if (args.action=='rollback')!=bool(args.backup):raise Failure('backup_required_only_for_rollback')
    os.umask(0o077)
    folder=apply(args.lease_owner) if args.action=='apply' else rollback(args.backup,args.lease_owner)
    print(json.dumps(dict(stage='applied' if args.action=='apply' else 'restored',backup=str(folder),
                          nativeFast=args.action=='apply',modelCalls=0,restarts=0)),flush=True)


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps(dict(stage='failed',reason=str(exc) if isinstance(exc,Failure) else type(exc).__name__)),flush=True)
        raise SystemExit(1)
