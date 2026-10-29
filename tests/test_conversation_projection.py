import time
import unittest
import hashlib
import json
from test_admin_panel import PanelTests,PREFIX


class ConversationProjectionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=PanelTests.asyncSetUp
    asyncTearDown=PanelTests.asyncTearDown
    login=PanelTests.login

    def seed_chat(self):
        now=time.time()
        with self.panel.state.bridge(writable=True) as db:
            db.execute("ALTER TABLE qq_reply_outbox ADD COLUMN body TEXT NOT NULL DEFAULT ''")
            for umo,peer in [('group-a','100'),('group-b','200')]:
                db.execute("INSERT INTO chats(umo,scope,peer_id,workspace_id,created_at,updated_at) VALUES(?,'group',?,'qa',?,?)",(umo,peer,now,now))
            db.execute("INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,created_at,updated_at,activity_at,report_at) VALUES('goal','group-a','alice','检查项目','hapi','normal','running',?,?,?,?)",(now,now,now,now))
        return now,hashlib.sha256(b'group-a').hexdigest()[:24]

    def incoming(self,row,stamp,state='running',read_at=None):
        with self.panel.state.bridge(writable=True) as db:
            db.execute("INSERT INTO messages(id,umo,message_id,sender_id,sender_name,sent_at,text,created_at) VALUES(?,'group-a',?,'alice','Alice',?,'补充要求',?)",(row,str(row),stamp,stamp))
            db.execute("INSERT INTO conversation_inbox(message_row_id,umo,sender_id,task_id,state,read_at,created_at) VALUES(?,'group-a','alice','goal',?,?,?)",(row,state,read_at,stamp))

    def outgoing(self,message,reply,stamp,*,umo='group-a',state='sent',kind='progress',receipt=None,body='正在检查'):
        if receipt is None:receipt=[dict(transport='onebot',message_id=900,retcode=0,status='ok')]
        with self.panel.state.bridge(writable=True) as db:
            db.execute('INSERT INTO qq_reply_outbox(umo,task_id,message_id,reply_id,identity,kind,state,receipt,created_at,body) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (umo,'goal',str(message),reply,'private-digest',kind,state,json.dumps(receipt),stamp,body))

    async def test_timeline_shows_reply_and_exact_insert_ack_without_completing_goal(self):
        now,cid=self.seed_chat();self.incoming(1,now,read_at=now+1);self.incoming(2,now+2,read_at=now+3)
        with self.panel.state.bridge(writable=True) as db:
            db.execute("INSERT INTO task_receipts VALUES('goal','steer_accepted','turn-local','2',?)",(now+4,))
        self.outgoing(2,'progress',now+5)
        self.outgoing(2,'other-window',now+6,umo='group-b',body='OTHER_WINDOW_SECRET')
        await self.login()
        response=await self.client.get(PREFIX+'/conversations/'+cid)
        data=await response.json();self.assertEqual(response.status,200)
        self.assertEqual(len(data['messages']),3)
        first,second,reply=data['messages']
        self.assertIsNone(first['executorAcceptedAt'])
        self.assertIsNotNone(second['executorAcceptedAt'])
        self.assertEqual(second['goalStatus'],'running')
        self.assertEqual(reply['replyToMessageId'],'2')
        self.assertEqual(reply['replyToSenderName'],'Alice')
        self.assertEqual(reply['replyKind'],'progress')
        self.assertEqual(reply['deliveryStatus'],'delivered')
        self.assertNotIn('OTHER_WINDOW_SECRET',json.dumps(data))
        self.assertNotIn('private-digest',json.dumps(data))
        self.assertEqual(data['conversation']['lastSenderName'],'机器人')
        self.assertEqual(data['conversation']['lastMessageSnippet'],'正在检查')

    async def test_uncertain_or_legacy_receipt_never_claims_delivery(self):
        now,cid=self.seed_chat();self.incoming(1,now,state='completed')
        for n,receipt in enumerate([[],[dict(message_id=1)], [dict(transport='onebot',message_id=True)], [dict(transport='onebot',message_id=9,retcode=1)]]):
            self.outgoing(1,str(n),now+n+1,kind='final',receipt=receipt,body='api_key=secret-for-test')
        self.outgoing(1,'pending',now+5,state='sending')
        self.outgoing(1,'failed',now+6,state='failed')
        data=self.panel.ledger.conversations(cid)
        replies=[m for m in data['messages'] if m['isBot']]
        self.assertEqual([m['deliveryStatus'] for m in replies],['unknown']*5+['failed'])
        self.assertNotIn('secret-for-test',json.dumps(data))
        self.assertEqual(data['messages'][0]['ingressState'],'completed')
        self.assertIsNone(data['messages'][0]['executorAcceptedAt'])

    async def test_timeline_bound_and_empty_text_reply_are_explicit(self):
        now,cid=self.seed_chat()
        # QQ timestamps have second precision; simultaneous arrivals keep row order.
        for row in range(1,107):self.incoming(row,now)
        self.outgoing(106,'attachment',now+107,body='')
        data=self.panel.ledger.conversations(cid)
        self.assertEqual(len(data['messages']),100)
        self.assertTrue(data['conversation']['historyTruncated'])
        self.assertEqual(data['messages'][0]['id'],'8')
        self.assertTrue(data['messages'][-1]['isBot'])
        self.assertTrue(data['messages'][-1]['bodyUnavailable'])
        self.assertEqual(len({m['id'] for m in data['messages']}),100)

    async def test_old_outbox_without_body_is_still_readable(self):
        now,cid=self.seed_chat();self.incoming(1,now)
        self.outgoing(1,'legacy',now+1)
        with self.panel.state.bridge(writable=True) as db:db.execute('ALTER TABLE qq_reply_outbox DROP COLUMN body')
        data=self.panel.ledger.conversations(cid)
        self.assertTrue(data['messages'][-1]['bodyUnavailable'])

    async def test_chat_turn_is_auditable_but_not_a_work_count(self):
        now=time.time()
        with self.panel.state.bridge(writable=True) as db:
            db.execute("ALTER TABLE tracked_tasks ADD COLUMN record_kind TEXT NOT NULL DEFAULT 'task'")
            for task,kind in [('work','task'),('hello','conversation')]:
                db.execute('INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,created_at,updated_at,activity_at,report_at,record_kind) '
                    "VALUES(?,'u','alice',?,'hapi','normal','blocked',?,?,?,?,?)",(task,task,now,now,now,now,kind))
        await self.login()
        response=await self.client.get(PREFIX+'/tasks')
        data=await response.json()
        self.assertEqual([t['id'] for t in data['items']],['work'])
        overview=await (await self.client.get(PREFIX+'/overview')).json()
        self.assertEqual(overview['counts']['todayTasksTotal'],1)
        self.assertEqual(len(self.panel.ledger.task_summaries()),1)
        self.assertEqual(self.panel.ledger.tasks(task_id='hello')['id'],'hello')


if __name__=='__main__':unittest.main()
