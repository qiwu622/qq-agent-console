"""Opening/typing in a QQ window must not become a user task or a reply."""
import asyncio
import types
import unittest
import uuid
from unittest.mock import patch

import test_group_concurrency as base


class PresenceTests(base.GroupConcurrencyTests):
    async def test_empty_private_message_never_prompts_for_tasks(self):
        for mid,text in [(1,''),(2,'  \n '),(3,'[MSG_ID:empty]')]:
            event=base.Event(mid,sender='admin',group='',text=text)
            event.message_str=text
            event.unified_msg_origin='qq:FriendMessage:admin'
            event.get_session_id=lambda:'admin'
            event.message_obj.raw_message={'post_type':'message','message_type':'private'}
            event.message_obj.message=[]
            await self.plugin.bridge_all_messages(event)
            self.assertTrue(event.stopped)
            self.assertFalse(event.sent)
        self.assertEqual(self.calls,[])
        with self.plugin.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messages').fetchone()[0],0)

    @staticmethod
    def notice(number,*,notice_type='input_status',sub_type='',group=''):
        event=base.Event(number,sender='admin',group=group)
        event.message_str=''
        event.unified_msg_origin='qq:GroupMessage:'+group if group else 'qq:FriendMessage:admin'
        event.get_session_id=lambda:group or 'admin'
        event.message_obj.message=[]
        event.message_obj.message_id=uuid.uuid4().hex
        event.message_obj.raw_message={'post_type':'notice','notice_type':notice_type,
            'sub_type':sub_type,'user_id':'admin','status_text':'typing' if number%2 else ''}
        return event

    async def test_burst_of_private_input_notices_is_silent_and_not_persisted(self):
        events=[self.notice(i) for i in range(30)]
        await asyncio.gather(*(self.plugin.bridge_all_messages(e) for e in events))
        self.assertTrue(all(e.stopped for e in events),'prevent fallback LLM replies too')
        self.assertEqual(sum(len(e.sent) for e in events),0)
        self.assertEqual(self.calls,[])
        with self.plugin.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messages').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM request_claims').fetchone()[0],0)

    async def test_typing_during_actual_private_task_does_not_insert_a_request(self):
        self.plugin.config['private_live_inbox']=True
        event=base.Event(100,sender='admin',group='',text='完成我给出的任务')
        event.unified_msg_origin='qq:FriendMessage:admin';event.get_session_id=lambda:'admin'
        self.submit(event);await asyncio.wait_for(self.entered.wait(),2)
        notices=[self.notice(i) for i in range(8)]
        for notice in notices:await self.plugin.bridge_all_messages(notice)
        inbox=self.plugin._group_inboxes[event.unified_msg_origin]
        self.assertEqual(set(inbox.items),{'100'})
        self.assertFalse(any(e.sent for e in notices))
        await self.drain()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(len(event.sent),1)

    async def test_group_presence_cannot_consume_followup_watch(self):
        self.plugin.config['group_live_inbox']=True
        event=base.Event(100,sender='admin',group='123',text='稍后补图')
        self.submit(event);await asyncio.wait_for(self.entered.wait(),2)
        await self.plugin._call_qq_tool(event.unified_msg_origin,'qq_watch_followups',{'action':'start','message_id':'100'})
        notice=self.notice(1,notice_type='notify',sub_type='input_status',group='123')
        await self.plugin.bridge_all_messages(notice)
        watch=self.plugin._conversation_state().active_watch(event.unified_msg_origin,'admin')
        self.assertEqual(watch['received'],0)
        self.assertEqual(len(self.plugin._group_inboxes[event.unified_msg_origin].items),1)
        await self.drain()

    def test_protocol_types_are_not_inferred_from_non_null_message_array(self):
        for post_type in ('notice','meta_event','request','message_sent'):
            event=self.notice(1);event.message_obj.raw_message['post_type']=post_type
            self.assertFalse(self.plugin._is_message_event(event),post_type)
        event=self.notice(2);event.message_obj.raw_message['post_type']='message'
        self.assertTrue(self.plugin._is_message_event(event))

    async def test_notice_filter_preserves_poke_for_its_existing_plugin(self):
        event=self.notice(1,notice_type='notify',sub_type='poke')
        event.message_obj.raw_message['target_id']='999'
        await self.plugin.bridge_all_messages(event)
        self.assertFalse(event.stopped)
        self.assertFalse(event.sent)


for name in vars(base.GroupConcurrencyTests):
    if name.startswith('test_'):setattr(PresenceTests,name,None)

if __name__=='__main__':unittest.main()
