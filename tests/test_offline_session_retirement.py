"""Retire only abandoned chat bindings; never change old tasks or approvals."""
import copy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from test_bridge import BridgeStore, runtime_mod
from test_relay_machine_routing import runtime, session, MACHINES


class OfflineRetirementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = BridgeStore(str(Path(self.temp.name) / 'bridge.db'))
        self.store.ensure_chat('chat', 'private', '1')
        self.store.set_session('chat', 'server', 'old')
        with self.store._connect() as db:
            db.execute('CREATE TABLE tracked_tasks(session_id,mode,status,updated_at,lease_until)')
            db.execute("INSERT INTO tracked_tasks VALUES ('old','server','blocked',100,0)")
        self.detail = {'active': False, 'thinking': False,
                       'agentState': {'requests': {'approval': {'createdAt': 100000}}}}

    def retire(self, detail=None):
        return self.store.retire_offline_session('chat', 'server', 'old',
                                                self.detail if detail is None else detail, now=1000)

    def test_detach_is_atomic_and_preserves_task_and_approval(self):
        before = copy.deepcopy(self.detail)
        self.assertTrue(self.retire())
        self.assertFalse(self.retire())
        with self.store._connect() as db:
            self.assertIsNone(db.execute('SELECT admin_session_id FROM chats').fetchone()[0])
            self.assertEqual(tuple(db.execute('SELECT * FROM tracked_tasks').fetchone()),
                             ('old', 'server', 'blocked', 100, 0))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_log WHERE action='offline_session_detached'").fetchone()[0], 1)
        self.assertEqual(self.detail, before)

    def test_live_unknown_or_recent_approval_is_never_detached(self):
        variants = [{'active': True}, {'thinking': True}, {'active': None}, {'thinking': None},
                    {'agentState': {'requests': {'r': {}}}},
                    {'agentState': {'requests': {'r': {'createdAt': 950000}}}},
                    {'agentState': {'requests': {}}}]
        for change in variants:
            with self.subTest(change=change):
                self.assertFalse(self.retire(dict(self.detail, **change)))

    def test_task_without_settled_evidence_or_with_lease_is_never_detached(self):
        for status, at, lease in [('running',100,0),('queued',100,0),('needs_input',100,0),
                                   ('blocked',950,0),('blocked',100,1100),('unknown',100,0)]:
            with self.store._connect() as db:
                db.execute('UPDATE tracked_tasks SET status=?,updated_at=?,lease_until=?', (status,at,lease))
            with self.subTest(status=status, at=at, lease=lease):
                self.assertFalse(self.retire())
        with self.store._connect() as db:
            db.execute('DELETE FROM tracked_tasks')
        self.assertFalse(self.retire())

    def test_changed_binding_or_wrong_scope_is_not_overwritten(self):
        self.store.set_session('chat','server','new')
        self.assertFalse(self.retire())
        self.assertFalse(self.store.retire_offline_session('chat','normal','old',self.detail,now=1000))

    def test_old_waiting_for_input_keeps_its_task_but_does_not_own_future_chat(self):
        with self.store._connect() as db:
            db.execute("INSERT INTO tracked_tasks VALUES ('old','server','waiting',100,0)")
        self.assertTrue(self.retire())
        with self.store._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tracked_tasks WHERE status='waiting'").fetchone()[0],1)


class RuntimeRetirementTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_approval_starts_fresh_only_after_ledger_detachment(self):
        fixture = OfflineRetirementTests(); fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        value = runtime('admin'); value.store = fixture.store
        detail = session('server-admin','admin-id')
        detail.update(fixture.detail)
        chat = {'umo':'chat','peer_id':'1','admin_session_id':'old'}
        with patch.object(runtime_mod.session_ops, 'fetch_session_detail', AsyncMock(return_value=detail),create=True), \
             patch.object(runtime_mod.session_ops, 'fetch_machines', AsyncMock(return_value=MACHINES),create=True), \
             patch.object(runtime_mod.session_ops, 'spawn_session', AsyncMock(return_value=(True,'ok','fresh')),create=True), \
             patch.object(runtime_mod.session_ops, 'rename_session', AsyncMock(),create=True), \
             patch.object(runtime_mod.session_ops, 'resume_session', AsyncMock(),create=True) as resume, \
             patch.object(runtime_mod.session_ops, 'abort_session', AsyncMock(),create=True) as abort:
            self.assertEqual(await value._ensure_session(None,chat,'server','/workspace'),'fresh')
        resume.assert_not_awaited()
        abort.assert_not_awaited()
        self.assertEqual(chat['admin_session_id'],'fresh')


if __name__ == '__main__':
    unittest.main()
