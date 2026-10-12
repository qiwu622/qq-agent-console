"""Synthetic SQLite history; no network, credentials, or QQ sends."""
import json,sqlite3,sys,tempfile,time
from pathlib import Path
from contextlib import contextmanager
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
from test_admin_panel import canonical_schema
from infra.admin_panel.projection import LedgerProjection

with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)/'bridge.db';canonical_schema(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO chats(umo,scope,peer_id,workspace_id,created_at,updated_at) VALUES('u','private','1','w',1,10000)")
        db.executemany("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,created_at,updated_at,activity_at,report_at) VALUES(?,'u','1','test','hapi','server','completed',?,?,?,?)",[(f't{i}',i+1,i+1,i+1,i+1) for i in range(10000)])
        db.executemany("INSERT INTO messages(id,umo,message_id,sender_id,sender_name,sent_at,text,created_at) VALUES(?,'u',?,'1',?,?,?,?)",[(i+1,str(i),'Needle旧人' if i==0 else 'Sender',i+1,'hello',i+1) for i in range(10000)])
        db.executemany("INSERT INTO conversation_inbox(message_row_id,umo,sender_id,task_id,created_at) VALUES(?,'u','1',?,?)",[(i+1,f't{i}',i+1) for i in range(10000)])
        db.execute("INSERT INTO qq_reply_outbox VALUES('u','t0','m','r','hash','final','failed','',1)")
    db.close()
    @contextmanager
    def bridge():
        db=sqlite3.connect(path);db.row_factory=sqlite3.Row
        try:yield db
        finally:db.close()
    projection=LedgerProjection(SimpleNamespace(bridge=bridge))
    for label,call in [('sender_search',lambda:projection.tasks({'query':'needle旧人'})),('failed_delivery_filter',lambda:projection.tasks({'deliveryStatus':'failed'})),('all_status_summaries',projection.task_summaries)]:
        started=time.perf_counter();items=call();elapsed=round((time.perf_counter()-started)*1000)
        assert len(items)==(10000 if label=='all_status_summaries' else 1)
        print(json.dumps(dict(check=label,ms=elapsed,items=len(items))),flush=True)
