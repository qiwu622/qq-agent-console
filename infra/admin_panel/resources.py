"""Read-only, scoped operational inventory; no downloads or historical replay."""
import shutil
from pathlib import Path
from .projection import safe, decode
from .state import ApiFailure, now_iso


def local_attachment(source, roots):
    raw=source.get('path','')
    if not isinstance(raw,str):return None
    for prefix,root in roots.items():
        if raw.startswith(prefix.rstrip('/')+'/'):
            base=Path(root).resolve();path=(base/raw[len(prefix.rstrip('/'))+1:]).resolve()
            if path.is_relative_to(base):return path
    return None


def resource_page(state, config, query):
    kind=query.get('kind','memory');umo=query.get('umo','');needle=query.get('query','')[:200]
    if kind not in ('memory','attachments','failures'):raise ApiFailure(400,'INVALID_KIND','无效资源类型')
    try:offset=max(0,int(query.get('offset',0)))
    except (ValueError,TypeError):raise ApiFailure(400,'INVALID_OFFSET','无效分页位置')
    with state.bridge() as db:
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        def count(table,where='1=1',expr='count(*)'):
            if table not in tables:return 0
            return db.execute('SELECT '+expr+' FROM '+table+' WHERE '+where+(' AND umo=?' if umo else ''),(umo,) if umo else ()).fetchone()[0] or 0
        record_filter=" AND record_kind='conversation'" if 'record_kind' in {r[1] for r in db.execute('PRAGMA table_info(tracked_tasks)')} else ' AND 0=1'
        if 'conversation_archived_at' in {r[1] for r in db.execute('PRAGMA table_info(tracked_tasks)')}:
            record_filter+=' AND COALESCE(conversation_archived_at,0)=0'
        summary=dict(memories=count('conversation_memory_sources','forgotten=0'),blocks=count('conversation_memory_blocks'),
                     files=count('attachments'),totalBytes=count('attachments',expr='sum(size)'),
                     chatFailures=count('tracked_tasks',"status IN ('blocked','failed')"+record_filter),
                     diskFreeBytes=shutil.disk_usage(state.bridge_path.parent).free,maxFileBytes=100*1024*1024,minFreeBytes=1024**3)
        scopes=[dict(id=r['umo'],title=('群聊 ' if r['scope']=='group' else '私聊 ')+r['peer_id']) for r in db.execute('SELECT umo,scope,peer_id FROM chats ORDER BY updated_at DESC LIMIT 300')]
        table={'memory':'conversation_memory_sources','attachments':'attachments','failures':'tracked_tasks'}[kind]
        items=[];total=0
        if table in tables:
            clauses=[];args=[]
            if umo:clauses.append('umo=?');args.append(umo)
            if kind=='memory':clauses.append('forgotten=0')
            if kind=='failures':clauses.append("status IN ('blocked','failed')")
            field={'memory':'text','attachments':'name','failures':"title || ' ' || error"}[kind]
            if needle:clauses.append('instr(lower('+field+'),lower(?))>0');args.append(needle)
            where=' WHERE '+' AND '.join(clauses) if clauses else ''
            total=db.execute('SELECT count(*) FROM '+table+where,args).fetchone()[0]
            order='updated_at' if kind=='failures' else 'created_at'
            for row in db.execute('SELECT * FROM '+table+where+' ORDER BY '+order+' DESC,id DESC LIMIT 50 OFFSET ?',[*args,offset]):
                r=dict(row);item=dict(id=str(r['id']),umo=r['umo'],time=now_iso(r[order]))
                if kind=='memory':item.update(title=('用户' if r['role']=='user' else '机器人')+' · '+str(r['message_id']),content=safe(r['text'],3000),status='可检索',truncated=len(r['text'])>3000)
                elif kind=='failures':item.update(title=safe(r['title'],120),content=safe(r['error'],1500),status='已归档异常' if r.get('conversation_archived_at') else '聊天受阻' if r.get('record_kind')=='conversation' else '任务受阻',taskId=r['id'])
                else:
                    source=decode(r['source_json'],{});path=local_attachment(source,config.get('attachmentRoots',{}))
                    try:size=path.stat().st_size if path and path.is_file() else None
                    except OSError:size=None
                    exists=size is not None;stored=source.get('kind')=='path'
                    item.update(title=safe(r['name'],160),content='原文件保留；下载不等于模型已读取全文',status='已保存' if exists else '文件缺失' if stored else '尚未转存',
                                size=size if exists else r['size'],downloadPath='/admin/api/v1/attachments/'+r['id'] if exists else None)
                items.append(item)
    return dict(kind=kind,items=items,total=total,offset=offset,hasMore=offset+len(items)<total,scopes=scopes,summary=summary)
