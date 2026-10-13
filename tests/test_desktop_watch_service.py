import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from test_bridge import load_module

module = load_module('astrbot_plugin_codex_qq_bridge.desktop_watch_service', 'desktop_watch_service.py')
THREAD = '01a11410-3bd2-7152-9c22-8d67ab099c74'
TURN = '01a1335a-52f5-7f91-9e5d-c127fd2bcdc3'
UMO = 'qq:FriendMessage:12345'


class DesktopWatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.now = [1000.0]
        self.path = Path(self.tmp.name)/'watch.db'
        self.store = module.DesktopWatchStore(self.path,'12345',lambda:self.now[0])
        self.snapshot = {'active':True,'status_known':True,'turn_id':TURN,'turn_status':'inProgress','latest_commentary':'正在检查真实问题'}
        self.desktop = types.SimpleNamespace(thread_status=AsyncMock(side_effect=lambda _:dict(self.snapshot)),
            resume_network_turn=AsyncMock(return_value={'status':'confirmed'}),monitor_keep_awake=AsyncMock())
        self.transport = types.SimpleNamespace(prepare=AsyncMock(),send=AsyncMock(return_value='qq-receipt-1'),lookup=AsyncMock(return_value=None))
        self.service = module.DesktopWatchService(self.store,self.desktop,self.transport)
        self.watch = self.store.register(UMO,THREAD,'当前工作',auto_resume=True)

    async def tick(self, advance=0):
        self.now[0] += advance
        await self.service.tick()

    def failed(self):
        self.snapshot.update(active=False,turn_status='failed',network_retryable=True,error='network failure')

    def test_panel_snapshot_is_read_only_and_does_not_expose_payloads(self):
        attempt, _ = self.store.reserve_resume(self.watch, TURN)
        self.store.resume_result(self.watch, TURN, 'confirmed')
        with self.store.db() as db:
            db.execute("INSERT INTO managed_desktop_notices VALUES(?,?,?,'sending','',?)", (self.watch['id'], 'unknown', 'PRIVATE_NOTICE_BODY', self.now[0]))
        self.store.update(self.watch['id'], last_error='Bearer PRIVATE_TOKEN')
        view = self.store.snapshot(running=True)
        self.assertEqual(view['workerState'], 'running')
        self.assertEqual(view['total'], 1)
        row = view['watches'][0]
        self.assertEqual(row['resumeConfirmed'], 1)
        self.assertEqual(row['noticeUnconfirmed'], 1)
        self.assertTrue(row['connectionUnconfirmed'])
        import json
        raw = json.dumps(view)
        for private in ('PRIVATE_TOKEN', 'PRIVATE_NOTICE_BODY', UMO, attempt['request_id']):
            self.assertNotIn(private, raw)
        self.assertEqual(self.store.rows()[0]['state'], 'watching')

    def test_panel_snapshot_expiry_worker_and_owner_are_independent(self):
        with self.store.db() as db:
            db.execute("INSERT INTO managed_desktop_watches(id,umo,thread_id,title,auto_resume,expires_at,created_at) VALUES('foreign','qq:FriendMessage:999','foreign','FOREIGN_TITLE',1,9000,1000)")
        self.now[0] = self.watch['expires_at'] + 1
        view = self.store.snapshot(running=False)
        self.assertEqual(view['workerState'], 'stopped')
        self.assertEqual(view['total'], 1)
        self.assertEqual(view['watches'][0]['state'], 'expired')
        self.assertFalse(view['watches'][0]['autoResume'])
        self.assertEqual(self.store.rows(UMO)[0]['state'], 'watching', 'read-only projection must not expire registrations')

    def test_panel_snapshot_prioritizes_open_watches_and_bounds_history(self):
        import uuid
        for i in range(15):
            row = self.store.register(UMO, str(uuid.uuid4()), 'finished '+str(i))
            self.store.update(row['id'], state='completed')
        view = self.store.snapshot(running=True)
        self.assertEqual(view['total'], 16)
        self.assertTrue(view['hasMore'])
        self.assertEqual(len(view['watches']), 12)
        self.assertEqual(view['watches'][0]['id'], self.watch['id'])

    async def test_progress_survives_restart_without_repeating_notice(self):
        await self.tick()
        self.assertEqual(self.transport.send.call_count,1)
        reopened = module.DesktopWatchStore(self.path,'12345',lambda:self.now[0])
        self.service = module.DesktopWatchService(reopened,self.desktop,self.transport)
        await self.tick(130)
        self.assertEqual(self.transport.send.call_count,1)
        self.assertEqual(reopened.rows()[0]['expires_at'],self.watch['expires_at'])

    async def test_progress_is_coalesced_and_ending_is_immediate(self):
        await self.tick()
        self.snapshot['latest_commentary'] = '新的进度'
        await self.tick(20)
        self.assertEqual(self.transport.send.call_count,1)
        self.snapshot.update(active=False,turn_status='completed',final_response='已完成并验证')
        await self.tick(10)
        self.assertEqual(self.transport.send.call_count,2)
        self.assertEqual(self.store.rows()[0]['state'],'completed')

    async def test_network_resume_occurs_once_and_continues_observing_new_turn(self):
        self.failed(); await self.tick()
        await self.tick(10)
        self.assertEqual(self.desktop.resume_network_turn.call_count,1)
        self.snapshot.update(active=True,turn_id='new-turn',turn_status='inProgress')
        await self.tick(10)
        self.assertEqual(self.store.rows()[0]['turn_id'],'new-turn')

    async def test_unknown_resume_is_not_replayed_after_restart(self):
        self.failed();self.desktop.resume_network_turn.side_effect=RuntimeError('ack lost')
        await self.tick()
        self.service=module.DesktopWatchService(module.DesktopWatchStore(self.path,'12345',lambda:self.now[0]),self.desktop,self.transport)
        await self.tick(40)
        self.assertEqual(self.desktop.resume_network_turn.call_count,1)

    async def test_unknown_status_does_not_resume_or_report_completion(self):
        self.snapshot.update(active=None,status_known=False,turn_status='failed',network_retryable=True)
        await self.tick();await self.tick(70);await self.tick(70)
        self.desktop.resume_network_turn.assert_not_called()
        self.assertEqual(self.store.rows()[0]['state'],'watching')
        self.assertEqual(self.transport.send.call_count,1)

    async def test_user_stop_and_completed_turns_never_resume(self):
        for status in ('interrupted','cancelled','completed'):
            self.snapshot.update(active=False,turn_status=status,network_retryable=True)
            self.store.update(self.watch['id'],state='watching',next_poll=0)
            await self.tick(20)
            self.assertEqual(self.store.rows()[0]['state'],status)
        self.desktop.resume_network_turn.assert_not_called()

    async def test_uncertain_qq_send_blocks_resend_until_receipt_is_found(self):
        self.transport.send.side_effect=RuntimeError('lost receipt')
        await self.tick();await self.tick(130)
        self.assertEqual(self.transport.send.call_count,1)
        self.transport.lookup.return_value='original-qq-id'
        await self.tick(130)
        self.assertEqual(self.transport.send.call_count,1)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT state,receipt FROM managed_desktop_notices').fetchone()[:],('sent','original-qq-id'))

    async def test_stop_and_expiry_disable_automatic_resume(self):
        self.failed(); self.store.stop(UMO)
        await self.tick()
        self.desktop.thread_status.assert_not_called()
        self.store.update(self.watch['id'],state='watching')
        await self.tick(43201)
        self.desktop.resume_network_turn.assert_not_called()
        self.assertEqual(self.store.rows()[0]['state'],'expired')

    async def test_permissions_do_not_allow_group_or_other_private_chat(self):
        for umo in ('qq:GroupMessage:12345','qq:FriendMessage:999'):
            with self.assertRaises(PermissionError):self.store.register(umo,THREAD,'private')
            with self.assertRaises(PermissionError):self.store.stop(umo)

    async def test_resume_budget_is_not_reset_by_duplicate_registration(self):
        for i in range(3):
            self.failed();self.snapshot['turn_id']=str(i)
            await self.tick(70)
        self.store.register(UMO,THREAD,'same',auto_resume=True)
        self.snapshot['turn_id']='fourth';await self.tick(70)
        self.assertEqual(self.desktop.resume_network_turn.call_count,3)
        self.assertEqual(self.store.rows()[0]['state'],'failed')

    async def test_stop_while_status_request_is_pending_prevents_resume(self):
        async def stopped(_):
            self.store.stop(UMO)
            return dict(self.snapshot)
        self.failed();self.desktop.thread_status.side_effect=stopped
        await self.tick()
        self.desktop.resume_network_turn.assert_not_called()
        self.transport.send.assert_not_called()


if __name__=='__main__':unittest.main()
