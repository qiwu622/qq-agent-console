"""Session resets must preserve ownership and require execution receipts."""
import asyncio
import types
import unittest
from unittest.mock import AsyncMock,Mock,patch
import test_group_concurrency as base


class ChatResetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await base.GroupConcurrencyTests.asyncSetUp(self)
        self.plugin.runtime.client_for_mode=lambda _:None
    asyncTearDown=base.GroupConcurrencyTests.asyncTearDown
    submit=base.GroupConcurrencyTests.submit

    def private(self,number=1,sender='alice',text='/codex reset'):
        event=base.Event(number,sender=sender,group='',text=text)
        event.unified_msg_origin='qq:FriendMessage:'+sender
        event.get_session_id=lambda:sender
        return event

    def reply(self,event):
        return '\n'.join(getattr(c,'text','') for chain in event.sent for c in chain.chain)

    def saved_session(self,event,mode='normal'):
        p=self.plugin
        chat=p.store.ensure_chat(event.unified_msg_origin,'private',event.sender)
        p.store.set_mode(chat['umo'],mode)
        if mode != 'pc_admin':p.store.set_session(chat['umo'],mode,'original-session')
        return p.store.get_chat(chat['umo'])

    def connector(self,abort=(True,'ok'),archive=(True,'ok')):
        mock=types.SimpleNamespace(abort_session=AsyncMock(return_value=abort),archive_session=AsyncMock(return_value=archive))
        self.addCleanup(patch.stopall)
        patch.dict(self.plugin._handle_command.__globals__,session_ops=mock).start()
        return mock

    async def test_another_group_member_cannot_reset_shared_context(self):
        active=self.submit(base.Event(1,sender='alice'))
        await self.entered.wait()
        operations=self.connector()
        other=base.Event(2,sender='bob',text='/codex reset')
        try:
            await asyncio.wait_for(self.submit(other),1)
            self.assertIn('共享',self.reply(other))
            self.assertFalse(active.done())
            operations.abort_session.assert_not_called()
        finally:
            self.release.set();await asyncio.gather(*self.tasks,return_exceptions=True)

    async def test_abort_rejection_retains_private_session_and_does_not_archive(self):
        event=self.private();self.saved_session(event)
        operations=self.connector(abort=(False,'HTTP 503'))
        await self.plugin.bridge_all_messages(event)
        self.assertEqual(self.plugin.store.get_chat(event.unified_msg_origin)['public_session_id'],'original-session')
        operations.archive_session.assert_not_called()
        self.assertNotIn('已重置',self.reply(event))
        self.assertIn('未确认',self.reply(event))

    async def test_archive_failure_or_uncertain_abort_never_claims_reset_success(self):
        for n,raise_error in ((3,False),(4,True)):
            event=self.private(n);self.saved_session(event)
            operations=self.connector(archive=(False,'HTTP 503'))
            if raise_error:operations.abort_session.side_effect=TimeoutError('response lost')
            await self.plugin.bridge_all_messages(event)
            self.assertEqual(self.plugin.store.get_chat(event.unified_msg_origin)['public_session_id'],'original-session')
            self.assertNotIn('已重置',self.reply(event))
            self.assertIn('未确认',self.reply(event))

    async def test_successful_private_reset_uses_both_receipts_without_model(self):
        event=self.private();self.saved_session(event);operations=self.connector()
        await self.plugin.bridge_all_messages(event)
        self.assertIsNone(self.plugin.store.get_chat(event.unified_msg_origin)['public_session_id'])
        self.assertIn('已重置',self.reply(event))
        operations.abort_session.assert_awaited_once()
        operations.archive_session.assert_awaited_once()
        self.assertEqual(self.calls,[])

    async def test_reset_is_not_used_as_answer_to_pending_question(self):
        event=self.private();self.saved_session(event);operations=self.connector()
        self.plugin._pending_interactions[event.unified_msg_origin]={'sender_id':'alice'}
        resolve=self.plugin._resolve_interaction=AsyncMock()
        ticket=self.plugin._turn_queue.reserve(event.unified_msg_origin,'alice',group=False)
        await self.plugin._turn_queue.wait(ticket)
        try:
            await asyncio.wait_for(self.plugin.bridge_all_messages(event),1)
        finally:
            self.plugin._turn_queue.release(ticket)
        resolve.assert_not_called()
        operations.abort_session.assert_not_called()
        self.assertIn('等待',self.reply(event))
        self.assertNotIn('已重置',self.reply(event))

    async def test_pc_project_reset_preserves_binding_on_missing_receipt(self):
        event=self.private(sender='admin')
        chat=self.saved_session(event,'pc_admin')
        self.plugin.store.current_admin_task=Mock(return_value={'id':42,'session_id':'pc-session'})
        clear=self.plugin.store.clear_admin_task_session=Mock()
        self.plugin.runtime.admin_client=object();self.connector(archive=(False,'unavailable'))
        await self.plugin._handle_command(event,chat,'reset')
        clear.assert_not_called()
        self.assertIn('未确认',self.reply(event))

    async def test_admin_command_keeps_current_pc_project_target(self):
        event=self.private(sender='admin');self.saved_session(event,'pc_admin')
        self.plugin.store.current_admin_task=Mock(return_value={'id':42,'session_id':'pc-session'})
        self.plugin.store.clear_admin_task_session=Mock()
        self.plugin.runtime.admin_client=object();operations=self.connector()
        await self.plugin.bridge_all_messages(event)
        operations.abort_session.assert_awaited_once_with(self.plugin.runtime.admin_client,'pc-session')
        self.assertEqual(self.plugin.store.get_chat(event.unified_msg_origin)['mode'],'pc_admin')

    async def test_duplicate_reset_message_does_not_repeat_external_operations(self):
        event=self.private();self.saved_session(event);operations=self.connector()
        await self.plugin.bridge_all_messages(event)
        await self.plugin.bridge_all_messages(self.private())
        operations.abort_session.assert_awaited_once()
        operations.archive_session.assert_awaited_once()


if __name__=='__main__':unittest.main()
