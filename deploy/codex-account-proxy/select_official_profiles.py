"""Stage/validate or publish official QQ profiles through the existing panel.

Run stage first, then real HAPI admin/public acceptance using staged-profiles.json.
For an existing stage, bind validates its saved endpoint/route evidence and writes
acceptance-binding.json without a new model request. Merge those binding fields
with passed:true and the four case names in runtime-acceptance.json. Publish only
after real acceptance succeeds. Rollback restores selections, never task history.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path[:0]=['/opt/qq-agent-admin/deps','/opt/qq-agent-admin/current']
from infra.admin_panel.state import PanelState,now_iso
from infra.admin_panel.model_validation import fingerprint

DIR=Path('/root/qq-official-cutover')
ID='official-chatgpt-fast'
DRAFT=dict(providerId=ID,modelId='gpt-6-astra',harnessId='codex',enableReasoning=True,reasoningEffort='high')
CASES={'admin:direct','admin:tools','public:direct','public:tools'}
JOURNAL=DIR/'publish-journal.json'


def save(path,value):
    temp=path.with_suffix('.next')
    with temp.open('w',encoding='utf-8') as stream:
        os.fchmod(stream.fileno(),0o600)
        stream.write(json.dumps(value,ensure_ascii=False))
        stream.flush();os.fsync(stream.fileno())
    os.replace(temp,path)
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def selected(profile,draft):
    return all(profile.get(key)==draft.get(key) for key in DRAFT)


def acceptance_binding(state):
    """Bind real executor evidence to this exact stage and immutable routes."""
    path=DIR/'staged-profiles.json'
    staged=json.loads(path.read_text())
    endpoint=json.loads((DIR/'endpoint-validation.json').read_text())
    validation=state.get('model_validation',endpoint['id'])
    digest=fingerprint(state,DRAFT)
    assert (validation['status']=='passed' and validation.get('fingerprint')==digest
            and validation.get('checks') and all(c['status']=='passed' for c in validation['checks'])), 'Endpoint validation no longer matches this provider'
    assert set(staged['profiles'])=={'admin','public'}, 'Staged scopes changed'
    fingerprints={}
    for scope,profile in staged['profiles'].items():
        assert profile['scope']==scope and selected(profile,DRAFT), 'Staged selection changed'
        route=state.route(profile['runtimeModelId'],scope)
        assert route['providerId']==ID and route['modelId']==DRAFT['modelId'] and route['fingerprint']==digest, 'Staged route no longer matches the validated provider'
        fingerprints[scope]=route['fingerprint']
    return dict(stagedProfilesSha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                endpointValidationId=validation['id'],routeFingerprints=fingerprints)


def audit_confirms(state,actor,action,pid,started):
    # A unique panel-session actor distinguishes our lost HTTP response from a
    # concurrent operator selecting the same model at the same expectedVersion.
    with state.db() as db:
        return db.execute('SELECT 1 FROM audit WHERE actor=? AND action=? AND target=? AND status=? AND created>=? LIMIT 1',
                          (actor,action,pid,'success',started)).fetchone() is not None


def matches_result(current,result):
    return bool(result and current['version']==result['version'] and selected(current,result)
                and current.get('runtimeModelId')==result.get('runtimeModelId'))


def reconcile(state,journal,entry):
    """Classify a PUT/restore outcome without retrying or guessing ownership."""
    old=entry['before'];current=state.get('profile',old['id'])
    if matches_result(current,entry.get('restored')):
        return 'restored',current
    restore=entry.get('restoreAttempt')
    if (restore and current['version']==restore['expectedVersion']+1 and selected(current,old)
            and current.get('runtimeModelId')==old.get('runtimeModelId')
            and audit_confirms(state,restore['actor'],'profile.restore',old['id'],restore['startedAt'])):
        entry['restored']=current
        return 'restored',current
    if matches_result(current,old):
        return ('unchanged' if entry['state'] in ('pending','rejected') else 'unknown'),current
    if matches_result(current,entry.get('committed')):
        return 'owned',current
    if (entry.get('startedAt') is not None and current['version']==old['version']+1
            and selected(current,DRAFT)
            and audit_confirms(state,journal['actor'],'profile.save',old['id'],entry['startedAt'])):
        route=state.route(current['runtimeModelId'],old['scope'])
        if (route['providerId']==ID and route['modelId']==DRAFT['modelId']
                and route['fingerprint']==journal['binding']['routeFingerprints'][old['scope']]):
            entry['committed']=current
            return 'owned',current
    # In particular, a DB commit followed by publish_profiles/audit failure is
    # ambiguous. Do not overwrite it or another operator's update; retain the
    # durable journal for inspection instead of claiming rollback succeeded.
    return 'unknown',current


def rollback_owned(state,request,journal,actor):
    journal['status']='rolling_back';save(JOURNAL,journal)
    problems=[]
    # Inspect BOTH scopes even if the failed PUT never returned a response.
    for entry in reversed(journal['entries']):
        old=entry['before']
        try:
            outcome,current=reconcile(state,journal,entry)
            entry['observedVersion']=current['version'];entry['outcome']=outcome
            save(JOURNAL,journal)
            if outcome=='owned':
                entry['restoreAttempt']=dict(actor=actor,startedAt=time.time(),expectedVersion=current['version'])
                save(JOURNAL,journal)  # Write intent BEFORE the mutating request.
                try:
                    result=request('POST','/profiles/'+old['id']+'/restore',
                                   {'expectedVersion':current['version'],'historyVersion':old['version']})
                    assert result['version']==current['version']+1 and selected(result,old) and result.get('runtimeModelId')==old.get('runtimeModelId'), 'Unexpected restore response'
                    entry['restored']=result;entry['outcome']='restored';save(JOURNAL,journal)
                except Exception as exc:
                    entry['restoreErrorType']=type(exc).__name__
                    outcome,_=reconcile(state,journal,entry)
                    entry['outcome']=outcome;save(JOURNAL,journal)
                    if outcome!='restored':problems.append(old['scope'])
            elif outcome=='unknown':
                problems.append(old['scope'])
        except Exception as exc:
            entry['reconcileErrorType']=type(exc).__name__;problems.append(old['scope']);save(JOURNAL,journal)
    journal['status']='rollback_incomplete' if problems else 'rolled_back'
    save(JOURNAL,journal)
    print(json.dumps({'stage':journal['status'],'unresolvedScopes':sorted(set(problems)),'journal':str(JOURNAL)}),flush=True)
    return not problems


def main(action):
    assert os.geteuid()==0
    config=json.loads(Path('/etc/qq-agent-admin/config.json').read_text())
    state=PanelState(config['stateDir'],config['bridgeDb'])
    DIR.mkdir(mode=0o700,exist_ok=True)
    lock=(DIR/'selection.lock').open('a')
    fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
    actor='official-account-cutover-'+uuid.uuid4().hex
    raw,csrf=(None,None) if action=='bind' else state.create_session(actor)
    def request(method,path,payload=None):
        req=urllib.request.Request('http://127.0.0.1:6193/admin/api/v1'+path,method=method,
          data=json.dumps(payload).encode() if payload is not None else None,
          headers={'Cookie':'qq_panel_session='+raw,'X-CSRF-Token':csrf,'Origin':config['origin'],'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=30) as response:return json.load(response)
    try:
        if action=='stage':
            assert not JOURNAL.exists(), 'Existing publication journal must be reconciled before a new stage'
            old=state.list('profile');assert {p['scope'] for p in old}=={'admin','public'}
            before=DIR/'before-profiles.json'
            if not before.exists():
                save(before,old)
                with sqlite3.connect(state.path) as src,sqlite3.connect(DIR/'before-panel.db') as dst:src.backup(dst)
                (DIR/'before-panel.db').chmod(0o600)
                shutil.copy2(state.directory/'vault.key',DIR/'vault.key')
                shutil.copy2(Path(config['bridgeDb']).parent/'admin-panel/runtime-profiles.json',DIR/'before-runtime-profiles.json')
            else:
                baseline=json.loads(before.read_text())
                assert all(any(p['id']==b['id'] and matches_result(p,b) for p in old) for b in baseline), 'Profiles changed since the saved cutover baseline'
            provider=state.get('provider',ID,False)
            if not provider:
                provider=state.put('provider',ID,dict(label='ChatGPT 官方 · Fast · High',baseUrl='http://127.0.0.1:6197/v1',
                  protocol='openai_compatible',websiteUrl='https://chatgpt.com',credentialRef='vault:'+ID,
                  credentialStatus='untested',discoveredModelsCount=0,createdAt=now_iso(),trustedLocalEndpoint=True),
                  secret=Path('/etc/qq-official-adapter/token').read_text().strip(),create=True)
            assert provider['baseUrl']=='http://127.0.0.1:6197/v1'
            discovery=request('POST','/providers/discover',{'providerId':ID})
            print(json.dumps({'stage':'discovery','resultKeys':list(discovery)},ensure_ascii=False),flush=True)
            validation=request('POST','/model-validations',{**DRAFT,'requestId':'official-fast-'+uuid.uuid4().hex})
            for _ in range(50):
                if validation['status'] not in ('queued','running'):break
                time.sleep(5);validation=request('GET','/model-validations/'+validation['id'])
            save(DIR/'endpoint-validation.json',validation)
            print(json.dumps({'stage':'validation','status':validation['status'],'checks':validation['checks']},ensure_ascii=False),flush=True)
            assert validation['status']=='passed' and all(c['status']=='passed' for c in validation['checks']), 'All endpoint checks must pass'
            doc=json.loads((DIR/'before-runtime-profiles.json').read_text())
            for old_profile in old:
                scope=old_profile['scope']
                profile={**old_profile,**DRAFT,'version':old_profile['version']+1}
                profile['runtimeModelId']=state.create_route(scope,provider,DRAFT['modelId'],fingerprint(state,DRAFT))
                doc['profiles'][scope]=profile
            save(DIR/'staged-profiles.json',doc)
            binding=acceptance_binding(state)
            save(DIR/'acceptance-binding.json',binding)
            print(json.dumps({'stage':'staged','profiles':str(DIR/'staged-profiles.json'),'acceptanceBinding':str(DIR/'acceptance-binding.json'),'QQSelectionChanged':False}),flush=True)
        elif action=='bind':
            # Reads existing stage/validation/routes only; never rediscovers or
            # revalidates the provider and never submits a model request.
            binding=acceptance_binding(state)
            save(DIR/'acceptance-binding.json',binding)
            print(json.dumps({'stage':'bound','acceptanceBinding':str(DIR/'acceptance-binding.json'),
                              'QQSelectionChanged':False}),flush=True)
        elif action=='publish':
            assert not JOURNAL.exists(), 'Publication journal exists; inspect/rollback instead of retrying PUT'
            before=json.loads((DIR/'before-profiles.json').read_text())
            proof=json.loads((DIR/'runtime-acceptance.json').read_text())
            binding=acceptance_binding(state)
            assert proof.get('passed') is True and sorted(proof.get('cases',[]))==sorted(CASES), 'Real executor acceptance required'
            assert all(proof.get(key)==value for key,value in binding.items()), 'Executor evidence belongs to another stage, validation, or route'
            for old in before:
                current=state.get('profile',old['id'])
                assert matches_result(current,old), 'Profile changed during staging; inspect instead of overwriting'
            journal=dict(actor=actor,createdAt=time.time(),status='publishing',binding=binding,
                         entries=[dict(before=old,state='pending') for old in before])
            save(JOURNAL,journal)
            published=[]
            try:
                for entry in journal['entries']:
                    old=entry['before']
                    assert acceptance_binding(state)==binding, 'Provider or validation changed during publication'
                    entry.update(state='requesting',startedAt=time.time());save(JOURNAL,journal)
                    try:
                        result=request('PUT','/profiles/'+old['id'],{**DRAFT,'expectedVersion':old['version']})
                    except urllib.error.HTTPError as exc:
                        # These API rejections happen before state.put. A 5xx or
                        # lost transport response is still an unknown outcome.
                        if exc.code in (400,401,403,404,409,422):
                            entry['state']='rejected';save(JOURNAL,journal)
                        raise
                    assert result['version']==old['version']+1 and selected(result,DRAFT), 'Unexpected profile response'
                    entry.update(state='committed',committed=result);save(JOURNAL,journal)
                    published.append(result)
                    print(json.dumps({'stage':'published','scope':result['scope'],'model':result['modelId'],'effort':result['reasoningEffort'],'version':result['version']}),flush=True)
                save(DIR/'published-profiles.json',published)
                journal['status']='published';save(JOURNAL,journal)
            except BaseException as exc:
                journal['errorType']=type(exc).__name__;save(JOURNAL,journal)
                rollback_owned(state,request,journal,actor)
                raise
        elif action=='rollback':
            journal=json.loads(JOURNAL.read_text())
            assert rollback_owned(state,request,journal,actor), 'Unresolved outcome; journal retained and no unknown/foreign change overwritten'
        else:raise ValueError('Expected stage, bind, publish, or rollback')
    finally:
        try:
            if raw:state.logout(raw)
        finally:lock.close()


if __name__=='__main__':main(sys.argv[1])
