import json
import tempfile
import unittest
from pathlib import Path
from test_bridge import BridgeStore,load_module

mod=load_module('astrbot_plugin_codex_qq_bridge.conversation_state','conversation_state.py')
contract=load_module('astrbot_plugin_codex_qq_bridge.reply_contract','reply_contract.py')


class DurableStateTests(unittest.TestCase):
    def test_child_submission_is_not_parent_completion(self):
        row=self.message('external');parent=self.state.admit(row)['task_id']
        child=self.state.track_external(parent,'desktop','thread','turn')
        self.state.mark(row,'completed')
        self.assertEqual(self.state.get(parent)['status'],'waiting')
        self.state.update(child['id'],status='blocked',error='connection lost')
        self.state.reconcile_parent(parent)
        self.assertEqual(self.state.get(parent)['status'],'blocked')
        self.state.update(child['id'],status='completed',result='已修改并验证',error='')
        self.state.reconcile_parent(parent)
        self.assertEqual(self.state.get(parent)['status'],'completed')
        self.assertEqual(self.state.get(parent)['result'],'已修改并验证')
    def test_task_page_uses_same_state_with_read_only_expiring_scope(self):
        first=self.message('first');task=self.state.admit(first)['task_id']
        self.state.create(umo='another-private',owner='other',title='private',mode='normal')
        ticket=self.state.issue_view('g')
        self.assertIsNone(self.store.context_token_scope(ticket))
        self.state.mark(first,'blocked','image unavailable')
        view=self.state.view_tasks(ticket)
        self.assertEqual([(t['id'],t['status'],t['error']) for t in view],[(task,'blocked','image unavailable')])
        self.now[0]+=901
        with self.assertRaises(PermissionError):self.state.view_tasks(ticket)
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'state.db';self.store=BridgeStore(str(self.path))
        self.now=[1000.0];self.state=mod.ConversationState(self.path,lambda:self.now[0])
        self.store.ensure_chat('g','group','g')

    def message(self, mid, sender='u',text='请查看图片'):
        return self.store.add_message(umo='g',message_id=mid,sender_id=sender,sender_name=sender,sent_at=int(self.now[0]),text=text,attachments=[])

    def test_watch_backfills_only_owner_and_does_not_renew_on_restart(self):
        root=self.message('1'); task=self.state.admit(root)['task_id']
        follow=self.message('2',text='第二张'); other=self.message('3',sender='other')
        watch=self.state.start_watch('g',task,root)[0]
        self.assertEqual(self.state.backfill_watch(watch),[follow])
        self.assertIsNone(self.state.item(other))
        self.now[0]+=299
        self.state=mod.ConversationState(self.path,lambda:self.now[0])
        self.assertEqual(self.state.start_watch('g',task,root)[0]['expires_at'],1300)
        self.assertEqual(self.state.backfill_watch(watch),[])
        self.now[0]+=2
        self.assertIsNone(self.state.active_watch('g','u'))
        self.assertEqual(self.state.watch_status('g',task)[0]['state'],'expired')

    def test_twelve_message_limit_and_duplicate_delivery(self):
        root=self.message('root'); task=self.state.admit(root)['task_id'];watch=self.state.start_watch('g',task,root)[0]
        received=[]
        for i in range(15):
            row=self.message(str(i));received.append(self.state.consume_watch(watch,row))
            self.assertFalse(self.state.consume_watch(watch,row))
        self.assertEqual(sum(received),12)
        self.assertEqual(self.state.watch_status('g',task)[0]['state'],'limit')

    def test_reading_never_completes_and_restart_does_not_replay(self):
        row=self.message('x');task=self.state.admit(row)['task_id']
        self.state.read(row);self.assertEqual(self.state.item(row)['state'],'queued')
        self.state.mark(row,'running');self.state.recover()
        self.assertEqual(self.state.get(task)['status'],'blocked')
        self.assertEqual(self.state.rows('g'),[])

    def test_reply_receipt_persists_and_uncertain_send_cannot_repeat(self):
        row=self.message('x');task=self.state.admit(row)['task_id'];args=('g',task,'x','r','body','final')
        self.assertTrue(self.state.reserve_reply(*args))
        self.state=mod.ConversationState(self.path,lambda:self.now[0])
        with self.assertRaisesRegex(RuntimeError,'未知'): self.state.reserve_reply(*args)
        with self.assertRaisesRegex(RuntimeError,'未确认'):self.state.reserve_reply('g',task,'x','different-id','body','final')
        self.state.sent_reply('g',task,'x','r','qq123')
        self.assertFalse(self.state.reserve_reply(*args))
        with self.assertRaises(ValueError):self.state.reserve_reply('g',task,'x','r','changed','final')

    def test_clock_only_is_rejected_but_real_clock_question_is_allowed(self):
        self.assertTrue(contract.unrelated_clock_reply('2026年09月19日 17:48:14（CST，星期六）。',['查看四张图片。不要报时。']))
        self.assertTrue(contract.unrelated_clock_reply('[[QQ_MESSAGE:12]]2026年09月19日 17:48:14（CST，星期六）。[[/QQ_MESSAGE]]',['答题']))
        self.assertTrue(contract.unrelated_clock_reply('现在是 12:16:23。',['查看四张图片并输出答案','继续']))
        self.assertFalse(contract.unrelated_clock_reply('现在是 12:16:23。',['现在几点']))
        self.assertFalse(contract.unrelated_clock_reply('约定明天 12:16:23 执行。',['安排任务']))


if __name__=='__main__':unittest.main()
