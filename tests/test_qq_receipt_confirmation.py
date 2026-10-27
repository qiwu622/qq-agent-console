"""An awaited OneBot call is not evidence that the reply was delivered."""
import asyncio
import json
import types
import unittest

import test_conversation_state as durable
import test_group_concurrency as base


class OneBotEvent(base.Event):
    def __init__(self, number, response):
        super().__init__(number)
        self.transport_calls = []
        async def send(**kwargs):
            self.transport_calls.append(kwargs)
            return response
        self.bot = types.SimpleNamespace(send_group_msg=send, send_private_msg=send)

    async def send(self, chain):
        self.sent.append(chain)
        if hasattr(base, 'send_onebot'):
            await base.send_onebot(self, chain)
        else:
            await self.bot.send_group_msg(group_id=self.group, message=chain)


class ReceiptFlowTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit

    async def complete(self, event):
        self.plugin.config['group_live_inbox'] = True
        async def run(**kwargs):
            return base.runtime_mod.BridgeResult(text='answer', terminal=True,
                session_id='native:receipt-test', turn_id='terminal-'+event.message_obj.message_id)
        self.plugin.runtime.run = run
        await self.submit(event)
        state = self.plugin._conversation_state()
        return state, state.list(event.unified_msg_origin, include_conversations=True)[0]

    async def test_malformed_ack_never_completes_or_causes_another_send(self):
        responses = (None, {}, {'id': 'not-a-message-id'}, {'message_id': ''},
                     {'message_id': True}, {'message_id': 3, 'retcode': 1404},
                     {'message_id': 3, 'status': 'failed'})
        for number, response in enumerate(responses, 1):
            with self.subTest(response=response):
                event = OneBotEvent(number, response)
                event.group = str(120 + number)
                event.message_obj.group_id = event.group
                event.unified_msg_origin = 'qq:GroupMessage:' + event.group
                state, task = await self.complete(event)
                self.assertEqual(task['status'], 'blocked')
                self.assertEqual(len(event.transport_calls), 1)
                self.assertFalse(state.receipts(task['id'], 'qq_sent'))
                self.assertFalse(state.receipts(task['id'], 'terminal'))
                self.assertTrue(state.receipts(task['id'], 'qq_transport'))
                with state.db() as db:
                    outbox = db.execute('SELECT state FROM qq_reply_outbox WHERE task_id=?', (task['id'],)).fetchone()
                self.assertEqual(outbox['state'], 'sending')
                with self.assertRaisesRegex(RuntimeError, '未确认'):
                    state.reserve_reply(event.unified_msg_origin, task['id'], str(number), 'retry', 'answer', 'final')

    async def test_valid_ack_confirms_delivery_and_terminal(self):
        event = OneBotEvent(1, {'message_id': 123456789, 'retcode': 0, 'status': 'ok'})
        state, task = await self.complete(event)
        self.assertEqual(task['status'], 'completed')
        self.assertEqual(len(event.transport_calls), 1)
        self.assertTrue(state.receipts(task['id'], 'qq_sent'))
        self.assertTrue(state.receipts(task['id'], 'terminal'))

    async def test_adapter_returning_without_a_transport_call_is_not_delivered(self):
        event = OneBotEvent(1, {'message_id': 123})
        async def noop(chain):
            pass
        event.send = noop
        state, task = await self.complete(event)
        self.assertEqual(task['status'], 'blocked')
        self.assertFalse(event.transport_calls)
        self.assertFalse(state.receipts(task['id'], 'qq_sent'))

    async def test_bad_ack_does_not_discard_another_persons_answer(self):
        self.plugin.config['group_live_inbox'] = True
        bad, good = OneBotEvent(1, {}), OneBotEvent(2, {'message_id': 123})
        async def run(**kwargs):
            self.entered.set()
            await self.release.wait()
            kwargs['chat']['_group_inbox'].snapshot()
            return base.runtime_mod.BridgeResult(
                text='[[QQ_MESSAGE:1]]answer-one[[/QQ_MESSAGE]][[QQ_MESSAGE:2]]answer-two[[/QQ_MESSAGE]]',
                terminal=True, session_id='native:receipt-test', turn_id='terminal-mixed')
        self.plugin.runtime.run = run
        actor = self.submit(bad)
        await asyncio.wait_for(self.entered.wait(), 2)
        await self.plugin.bridge_all_messages(good)
        self.release.set()
        await actor
        state = self.plugin._conversation_state()
        tasks = {t['owner']: t for t in state.list(bad.unified_msg_origin, include_conversations=True)}
        self.assertEqual(tasks[bad.sender]['status'], 'blocked')
        self.assertEqual(tasks[good.sender]['status'], 'completed')
        self.assertEqual([len(e.transport_calls) for e in (bad, good)], [1, 1])
        self.assertTrue(state.receipts(tasks[good.sender]['id'], 'terminal'))


class ReceiptStorageTests(unittest.TestCase):
    setUp = durable.DurableStateTests.setUp
    message = durable.DurableStateTests.message

    def test_multi_part_receipts_are_preserved_as_valid_json(self):
        task = self.state.admit(self.message('root'))['task_id']
        receipts = [{'transport': 'onebot', 'action': 'send_group_msg',
                     'message_id': 1234567890 + i, 'retcode': 0, 'status': 'ok'} for i in range(10)]
        raw = json.dumps(receipts)
        self.assertGreater(len(raw), 1000)
        self.state.reserve_reply('g', task, 'root', 'final', 'answer with attachments', 'final')
        self.state.sent_reply('g', task, 'root', 'final', raw)
        with self.state.db() as db:
            saved = db.execute('SELECT receipt FROM qq_reply_outbox').fetchone()[0]
        self.assertEqual(json.loads(saved), receipts)


if __name__ == '__main__':
    unittest.main()
