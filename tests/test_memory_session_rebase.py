import unittest
from unittest.mock import AsyncMock,patch
from test_relay_machine_routing import runtime,session,MACHINES,runtime_mod


class MemorySessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_idle_session_rebases_without_aborting_or_replaying(self):
        value=runtime('admin')
        chat={'umo':'chat','peer_id':'1','admin_session_id':'old','_memory_rebase':True}
        with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value=session('server-admin','admin-id')),create=True), \
             patch.object(runtime_mod.session_ops,'fetch_machines',AsyncMock(return_value=MACHINES),create=True), \
             patch.object(runtime_mod.session_ops,'spawn_session',AsyncMock(return_value=(True,'ok','fresh')),create=True), \
             patch.object(runtime_mod.session_ops,'rename_session',AsyncMock(),create=True), \
             patch.object(runtime_mod.session_ops,'abort_session',AsyncMock(),create=True) as abort, \
             patch.object(runtime_mod.session_ops,'send_message',AsyncMock(),create=True) as send:
            self.assertEqual(await value._ensure_session(None,chat,'server','/workspace'),'fresh')
            abort.assert_not_awaited();send.assert_not_awaited()

    async def test_busy_approval_and_unknown_state_never_rebase(self):
        for fields in ({'thinking':True},{'thinking':None},{'agentState':{'requests':{'r':{}}}}):
            value=runtime('admin')
            detail=session('server-admin','admin-id');detail.update(fields)
            chat={'umo':'chat','peer_id':'1','admin_session_id':'old','_memory_rebase':True}
            with patch.object(runtime_mod.session_ops,'fetch_session_detail',AsyncMock(return_value=detail),create=True), \
                 patch.object(runtime_mod.session_ops,'fetch_machines',AsyncMock(return_value=MACHINES),create=True), \
                 patch.object(runtime_mod.session_ops,'spawn_session',AsyncMock(),create=True) as spawn:
                with self.assertRaises(runtime_mod.SessionTransitionBlocked):
                    await value._ensure_session(None,chat,'server','/workspace')
                self.assertEqual(chat['admin_session_id'],'old');spawn.assert_not_awaited()


if __name__=='__main__':unittest.main()
