import time
import unittest
from test_admin_panel import PanelTests,PREFIX


class ConversationProjectionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=PanelTests.asyncSetUp
    asyncTearDown=PanelTests.asyncTearDown
    login=PanelTests.login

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
