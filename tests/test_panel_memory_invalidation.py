"""Real panel writes invalidate only the affected conversation, atomically."""
import sys
import unittest
from pathlib import Path

import test_admin_panel as base

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'plugin'))
from astrbot_plugin_codex_qq_bridge.conversation_state import ConversationState
from astrbot_plugin_codex_qq_bridge.conversation_memory import ConversationMemory


class PanelMemoryInvalidationTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown=base.PanelTests.asyncTearDown
    login=base.PanelTests.login
    mutate=base.PanelTests.mutate

    async def asyncSetUp(self):
        await base.PanelTests.asyncSetUp(self)
        self.state=ConversationState(str(self.db))
        self.memory=self.state.memory
        self.entry=self.state.put_knowledge('group:a','owner','配色','OLD_VALUE')
        self.generation=self.memory.generation('group:a')
        self.memory.record_turn('group:a','server','old-session',self.generation)
        self.memory.record_turn('group:b','server','other-session',0)
        await self.login()

    def draft(self,**changes):
        return dict(title='配色',content='NEW_VALUE',scope='group_specific',
                    expectedVersion=1,requestId='memory-update-0001',**changes)

    async def test_update_invalidates_old_session_only_once_after_response_retry(self):
        path='/knowledge/'+self.entry['id'];draft=self.draft()
        for _ in range(2):
            response,result=await self.mutate('PUT',path,draft)
            self.assertEqual(response.status,200,result)
        self.assertEqual(self.memory.generation('group:a'),self.generation+1)
        self.assertTrue(self.memory.needs_rebase('group:a','server','old-session'))
        self.assertFalse(self.memory.needs_rebase('group:b','server','other-session'))
        context=self.memory.context('group:a')
        self.assertIn('NEW_VALUE',context);self.assertNotIn('OLD_VALUE',context)
        reopened=ConversationMemory(str(self.db))
        self.assertTrue(reopened.needs_rebase('group:a','server','old-session'))
        reopened.record_turn('group:a','server','new-session',reopened.generation('group:a'))
        self.assertFalse(reopened.needs_rebase('group:a','server','new-session'))

    async def test_delete_invalidates_once_preserves_audit_and_excludes_old_fact(self):
        for _ in range(2):
            response,result=await self.mutate('DELETE','/knowledge/'+self.entry['id'],
                dict(expectedVersion=1,requestId='memory-delete-0001'))
            self.assertEqual(response.status,200,result)
        self.assertEqual(self.memory.generation('group:a'),self.generation+1)
        self.assertTrue(self.memory.needs_rebase('group:a','server','old-session'))
        self.assertNotIn('OLD_VALUE',self.memory.context('group:a'))
        with self.panel.state.bridge() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM knowledge_versions WHERE entry_id=?',(self.entry['id'],)).fetchone()[0],1)

    async def test_global_library_create_does_not_invalidate_chat_sessions(self):
        draft=dict(title='Library',content='LIBRARY_ONLY',scope='global',requestId='memory-create-0001')
        for _ in range(2):
            response,result=await self.mutate('POST','/knowledge',draft)
            self.assertEqual(response.status,200,result)
        self.assertEqual(self.memory.generation('panel:global'),1)
        self.assertEqual(self.memory.generation('group:a'),self.generation)
        self.assertFalse(self.memory.needs_rebase('group:a','server','old-session'))
        self.assertNotIn('LIBRARY_ONLY',self.memory.context('group:a'))

    async def test_version_conflict_does_not_invalidate_memory(self):
        draft=self.draft();draft['expectedVersion']=99
        response,_=await self.mutate('PUT','/knowledge/'+self.entry['id'],draft)
        self.assertEqual(response.status,409)
        self.assertEqual(self.memory.generation('group:a'),self.generation)
        self.assertIn('OLD_VALUE',self.memory.context('group:a'))

    async def test_receipt_failure_rolls_back_memory_generation_and_fact(self):
        with self.panel.state.bridge(writable=True) as db:
            db.execute('CREATE TABLE panel_knowledge_receipts(request_id TEXT PRIMARY KEY,identity TEXT NOT NULL,body TEXT NOT NULL)')
            db.execute("CREATE TRIGGER reject_memory_receipt BEFORE INSERT ON panel_knowledge_receipts BEGIN SELECT RAISE(ABORT, 'injected'); END")
        response,_=await self.mutate('PUT','/knowledge/'+self.entry['id'],self.draft())
        self.assertNotEqual(response.status,200)
        self.assertEqual(self.memory.generation('group:a'),self.generation)
        context=self.memory.context('group:a')
        self.assertIn('OLD_VALUE',context);self.assertNotIn('NEW_VALUE',context)


if __name__=='__main__':unittest.main()
