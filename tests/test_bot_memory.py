import json
import tempfile
import unittest
from pathlib import Path
from test_bridge import BridgeStore, load_module

state_module = load_module('astrbot_plugin_codex_qq_bridge.conversation_state', 'conversation_state.py')


class BotMemoryTests(unittest.TestCase):
    def test_long_message_tail_constraints_survive_recent_and_older_context(self):
        self.message('这是背景介绍。' * 120 + '\n限制：火影项目不要修改。\n纠正：部署目标改成美国服务器。')
        self.assertIn('火影项目不要修改', self.state.memory.context('private-a'))
        for i in range(15):self.message('普通聊天'+str(i))
        context = self.state.memory.context('private-a')
        self.assertIn('火影项目不要修改', context)
        self.assertIn('部署目标改成美国服务器', context)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'bridge.db'
        self.store = BridgeStore(str(self.path))
        self.state = state_module.ConversationState(self.path)
        for scope in ('private-a', 'private-b', 'group'):
            self.store.ensure_chat(scope, 'group' if scope == 'group' else 'private', scope)

    def message(self, text, scope='private-a', owner='a', mid=None):
        return self.store.add_message(umo=scope, message_id=mid or str(self.counter()), sender_id=owner,
            sender_name=owner, sent_at=1000, text=text, attachments=[])

    def counter(self):
        self.count = getattr(self, 'count', 0) + 1
        return self.count

    def test_chat_is_a_turn_not_an_unfinished_work_item(self):
        row = self.message('你好')
        task = self.state.admit(row)['task_id']
        self.state.mark(row, 'blocked', 'upstream timeout')
        self.assertEqual(self.state.list('private-a', active=True), [])
        self.assertEqual(self.state.get(task)['record_kind'], 'conversation')
        self.assertIsNotNone(self.state.item(row))

    def test_continue_after_casual_conversation_does_not_require_a_work_item(self):
        row=self.message('讲个笑话')
        self.state.admit(row);self.state.mark(row,'completed')
        continuation=self.message('继续')
        record=self.state.admit(continuation)
        self.assertEqual(self.state.get(record['task_id'])['record_kind'],'conversation')
        self.assertEqual(self.state.list('private-a',active=True),[])

    def test_correction_prefers_live_goal_over_old_blocked_goal(self):
        old = self.state.admit(self.message('检查昨天的报错'))['task_id']
        self.state.update(old, status='blocked', error='old')
        live = self.state.admit(self.message('新任务：检查服务器负载'))['task_id']
        self.state.update(live, status='running')
        row = self.message('改成只检查美国服务器，先别重启')
        self.assertEqual(self.state.admit(row)['task_id'], live)

    def test_search_is_scoped_and_returns_original_reference_after_compression(self):
        first = self.message('酒馆历史孔隙的提示词模板保存在世界书里')
        self.message('绝密其他人的历史孔隙', scope='private-b', owner='b')
        for i in range(45): self.message(f'普通聊天第{i}条')
        memory = self.state.memory
        context = memory.context('private-a', '历史孔隙', max_row_id=46)
        hits = memory.search('private-a', '历史孔隙')
        self.assertTrue(any(h['message_row_id'] == first for h in hits))
        self.assertNotIn('绝密', json.dumps(hits, ensure_ascii=False))
        self.assertNotIn('绝密', context)
        self.assertLessEqual(len(context), 8000)
        self.assertIn('摘录', context)
        self.assertEqual(len(self.store.recent_messages('private-a', 200)), 46)
        source_id = next(h['id'] for h in hits if h['message_row_id'] == first)
        self.assertIsNone(memory.read('private-b', source_id))

    def test_cutoff_does_not_consume_late_message_and_restart_keeps_archive(self):
        for i in range(30): cutoff = self.message(f'历史消息{i}')
        memory = self.state.memory
        before = memory.context('private-a', '', max_row_id=cutoff)
        late = self.message('之后改成蓝色，不要红色')
        self.assertNotIn('蓝色', memory.context('private-a', '', max_row_id=cutoff))
        restarted = state_module.ConversationState(self.path).memory
        self.assertIn('蓝色', restarted.context('private-a', '', max_row_id=late))
        self.assertTrue(before)

    def test_confirmed_reply_is_searchable_but_uncertain_reply_is_not(self):
        row = self.message('帮我查端口')
        task = self.state.admit(row)['task_id']
        body = json.dumps({'text':'已经确认端口 8123 可达'}, ensure_ascii=False)
        self.state.reserve_reply('private-a',task,'1','reply',body,'final')
        self.assertEqual(self.state.memory.search('private-a','8123'), [])
        self.state.sent_reply('private-a',task,'1','reply','[{"message_id":"bot1"}]')
        self.assertTrue(self.state.memory.search('private-a','8123'))

    def test_forget_excludes_archive_and_search_without_deleting_original(self):
        row = self.message('我的临时项目叫紫色风车', scope='group', owner='a')
        for i in range(30): self.message(f'其他消息{i}', scope='group', owner='b')
        memory = self.state.memory
        memory.context('group', '紫色风车')
        hit = memory.search('group','紫色风车')[0]
        with self.assertRaises(PermissionError): memory.forget('group','b',hit['id'])
        self.assertTrue(memory.forget('group','a',hit['id']))
        self.assertEqual(memory.search('group','紫色风车'), [])
        self.assertNotIn('紫色风车', memory.context('group','紫色风车'))
        self.assertIsNotNone(self.store.message_detail('group',str(row)))

    def test_updated_fact_wins_and_deleted_fact_is_not_injected(self):
        item = self.state.put_knowledge('private-a','a','配色','红色',kind='preference')
        self.assertIn('红色',self.state.memory.context('private-a','配色'))
        self.state.put_knowledge('private-a','a','配色','蓝色',kind='preference',expected_version=1)
        context = self.state.memory.context('private-a','配色')
        self.assertIn('蓝色', context)
        self.assertNotIn('红色', context)
        self.state.forget('private-a','a',item['id'])
        self.assertNotIn('蓝色',self.state.memory.context('private-a','配色'))

    def test_long_backlog_does_not_hide_latest_correction(self):
        with self.store._connect() as db:
            db.executemany('INSERT INTO messages(umo,message_id,sender_id,sender_name,sent_at,text,created_at) VALUES(?,?,?,?,?,?,?)',
                [('private-a',str(i),'a','a',i,'旧背景'+str(i),i) for i in range(1,620)])
        last=self.message('最新纠正：选蓝色而非红色',mid='latest')
        self.assertIn('最新纠正',self.state.memory.context('private-a','',max_row_id=last))

    def test_forget_and_fact_update_invalidate_old_execution_context(self):
        memory=self.state.memory
        memory.record_turn('private-a','server','s',0)
        self.assertFalse(memory.needs_rebase('private-a','server','s'))
        item=self.state.put_knowledge('private-a','a','配色','蓝色')
        self.assertTrue(memory.needs_rebase('private-a','server','s'))
        memory.record_turn('private-a','server','fresh',memory.generation('private-a'))
        self.assertFalse(memory.needs_rebase('private-a','server','fresh'))
        self.state.forget('private-a','a',item['id'])
        self.assertTrue(memory.needs_rebase('private-a','server','fresh'))


if __name__ == '__main__': unittest.main()
