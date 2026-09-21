"""Real routing seam: insertions must join the running agent and retain recipients."""
import asyncio
import json
import types
import unittest

import test_group_concurrency as base
Event = base.Event


class LiveGroupTests(base.GroupConcurrencyTests):
    # Reuse only the fixture; old FIFO expectations describe the private/legacy path.
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.plugin.config['group_live_inbox'] = True

    async def test_insertions_are_visible_in_same_turn_without_queue_notice(self):
        events = [Event(i) for i in range(4)]
        self.submit(events[0])
        await self.entered.wait()
        for e in events[1:]: await asyncio.wait_for(self.plugin.bridge_all_messages(e), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(any(e.sent for e in events))
        inbox = await self.plugin._call_qq_tool(events[0].unified_msg_origin, 'qq_group_inbox', {})
        data = json.loads(inbox['text'])
        self.assertEqual([x['message_id'] for x in data['messages']], ['0','1','2','3'])
        self.assertTrue(data['reply_now'])
        for i, e in enumerate(events):
            await self.plugin._call_qq_tool(e.unified_msg_origin, 'qq_group_reply',
                {'message_id':str(i),'text':f'answer-{i}','reply_id':f'r{i}','done':True})
        await self.drain()
        self.assertEqual(len(self.calls), 1)
        for i,e in enumerate(events):
            self.assertEqual(len(e.sent),1)
            self.assertEqual(e.sent[0].chain[0].id,str(i))

    async def test_partial_reply_idempotence_and_unknown_recipient(self):
        event = Event(1)
        self.submit(event)
        await self.entered.wait()
        args = {'message_id':'1','text':'先说结论。','reply_id':'part-1','done':False}
        for _ in range(2): await self.plugin._call_qq_tool(event.unified_msg_origin,'qq_group_reply',args)
        self.assertEqual(len(event.sent),1)
        with self.assertRaises(ValueError):
            await self.plugin._call_qq_tool(event.unified_msg_origin,'qq_group_reply',{**args,'message_id':'foreign'})
        await self.plugin._call_qq_tool(event.unified_msg_origin,'qq_group_reply',{**args,'text':'补充。','reply_id':'part-2','done':True})
        await self.drain()
        self.assertEqual(len(event.sent),2)

    async def test_inserted_sender_owns_qq_tool_context(self):
        import contextvars
        self.plugin._tool_event = contextvars.ContextVar('test-tool-event',default=None)
        events=[Event(1,sender='alice'),Event(2,sender='bob')]
        self.submit(events[0])
        await self.entered.wait()
        await self.plugin.bridge_all_messages(events[1])
        seen=[]
        async def call(umo,name,args,*,event_override=None):
            seen.append((event_override.get_sender_id(),args,self.plugin._tool_event.get().get_sender_id()))
            return {'text':'ok'}
        self.plugin.qq_tool_bridge=types.SimpleNamespace(call_tool=call)
        await self.plugin._call_qq_tool(events[0].unified_msg_origin,'remind_me',{'qq_message_id':'2','text':'hello'})
        self.assertEqual(seen,[('bob',{'text':'hello'},'bob')])
        self.assertIsNone(self.plugin._tool_event.get())
        with self.assertRaises(ValueError):
            await self.plugin._call_qq_tool(events[0].unified_msg_origin,'remind_me',{'text':'wrong'})
        await self.drain()

    async def test_fifty_people_join_one_turn_without_crash_or_crossed_replies(self):
        events=[Event(i) for i in range(50)]
        self.submit(events[0])
        await self.entered.wait()
        await asyncio.gather(*(self.plugin.bridge_all_messages(e) for e in events[1:]))
        self.assertEqual(len(self.calls),1)
        self.assertFalse(any(e.sent for e in events))
        umo=events[0].unified_msg_origin
        data=json.loads((await self.plugin._call_qq_tool(umo,'qq_group_inbox',{}))['text'])
        self.assertEqual(len(data['messages']),50)
        await asyncio.gather(*(self.plugin._call_qq_tool(umo,'qq_group_reply',
            {'message_id':str(i),'reply_id':'r','text':f'answer {i}','done':True}) for i in range(50)))
        await self.drain()
        self.assertEqual(len(self.calls),1)
        for i,e in enumerate(events):
            self.assertEqual(len(e.sent),1)
            self.assertEqual(e.sent[0].chain[0].id,str(i))

    async def test_twenty_people_fifty_interleaved_supplements_complete_exact_owners(self):
        from unittest.mock import patch
        events=[Event(i,sender='person-'+str(i%20),text=('回答题目' if i<20 else '补充图片')+str(i)) for i in range(50)]
        with patch.object(base.namespace['file_ops'],'extract_files_from_message',side_effect=lambda e:[{'kind':'url','url':'https://example.test/'+e.message_obj.message_id+'.png','componentType':'image'}]):
            self.submit(events[0]);await self.entered.wait()
            for e in events[1:]:await self.plugin.bridge_all_messages(e)
        umo=events[0].unified_msg_origin;state=self.plugin._conversation_state()
        inbox=self.plugin._group_inboxes[umo];inbox.snapshot()
        self.assertEqual(len({i['task_id'] for i in inbox.items.values()}),20)
        for task in state.list(umo,limit=100):
            for aid in state.required_attachments(task['id']):state.receipt(task['id'],'attachment_native',aid)
        for i,e in enumerate(events[:20]):
            await self.plugin._group_reply(umo,inbox,{'message_id':str(i),'reply_id':'final','kind':'final','text':'answer-'+e.sender})
        await self.drain()
        self.assertEqual(sum(len(e.sent) for e in events),20)
        self.assertTrue(all(t['status']=='completed' for t in state.list(umo,limit=100)))
        for i,e in enumerate(events[:20]):
            self.assertEqual(e.sent[0].chain[0].id,str(i))
            self.assertEqual(e.sent[0].chain[-1].text,'answer-'+e.sender)

    async def test_unread_arrival_at_finalization_is_handled_in_following_round(self):
        first,late=Event(1),Event(2)
        self.submit(first)
        await self.entered.wait()
        await self.plugin.bridge_all_messages(late)
        await self.drain()
        self.assertEqual(len(self.calls),2)
        self.assertEqual(first.sent[-1].chain[0].id,'1')
        self.assertEqual(late.sent[-1].chain[0].id,'2')

    async def test_runtime_failure_after_tool_reply_does_not_send_contradictory_error(self):
        event=Event(1)
        async def run(**kw):
            await self.plugin._call_qq_tool(event.unified_msg_origin,'qq_group_reply',
                {'message_id':'1','reply_id':'r','text':'已完成。','done':True})
            raise RuntimeError('final stream failed after delivery')
        self.plugin.runtime.run=run
        self.submit(event)
        await self.drain()
        self.assertEqual(len(event.sent),1)
        self.assertEqual(event.sent[0].chain[-1].text,'已完成。')


# Do not run inherited FIFO tests twice.
for name in list(vars(base.GroupConcurrencyTests)):
    if name.startswith('test_'):
        setattr(LiveGroupTests, name, None)

if __name__ == '__main__': unittest.main()
