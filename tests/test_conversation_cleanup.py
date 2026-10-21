import unittest
import test_conversation_state as base


class ConversationCleanupTests(unittest.TestCase):
    setUp = base.DurableStateTests.setUp
    message = base.DurableStateTests.message

    def test_seventy_eight_old_records_do_not_block_current_goal(self):
        old=[]
        for i in range(78):
            t=self.state.create(umo='g',owner='u',title='旧工作 '+str(i),mode='normal')
            self.state.update(t['id'],status='blocked',error='旧错误');old.append(t['id'])
        self.now[0]+=86401
        goal=self.state.admit(self.message('current',text='检查今天的错误'))['task_id']
        self.state.mark(self.store.message_detail('g','current')['id'],'blocked','连接中断')
        self.assertEqual(self.state.admit(self.message('continue',text='继续'))['task_id'],goal)
        self.assertEqual(len(self.state.list(active=True)),1)
        self.assertEqual(len(self.state.list(limit=200)),79)
        self.assertEqual(self.state.get(old[0])['error'],'旧错误')

    def test_bare_continue_uses_latest_human_goal_not_background_update(self):
        first=self.state.admit(self.message('one',text='检查服务器'))['task_id']
        second=self.state.admit(self.message('two',text='新任务：写摘要'))['task_id']
        self.now[0]+=10;self.state.update(first,progress='后台状态更新')
        self.assertEqual(self.state.admit(self.message('next',text='继续'))['task_id'],second)

    def test_closed_recent_goal_does_not_resurrect_older_work(self):
        self.state.admit(self.message('one',text='检查服务器'))
        row=self.message('two',text='新任务：写摘要');self.state.admit(row);self.state.mark(row,'completed')
        with self.assertRaisesRegex(ValueError,'最近.*结束'):
            self.state.admit(self.message('next',text='继续'))

    def test_archived_goal_can_be_explicitly_resumed_with_receipts(self):
        row=self.message('one',text='检查服务器');task=self.state.admit(row)['task_id']
        self.state.mark(row,'blocked','连接断开');self.state.receipt(task,'tool_result','done','保留的执行记录')
        self.now[0]+=86401;self.state.archive_stale_conversations()
        self.assertTrue(self.state.get(task)['conversation_archived_at'])
        self.assertEqual(self.state.resolve_reply_task('g','u','one'),task)
        self.state.admit(self.message('next',text='继续任务 '+task),task_id=task)
        self.assertFalse(self.state.get(task)['conversation_archived_at'])
        self.assertEqual(len(self.state.receipts(task)),1)

    def test_active_execution_and_live_children_are_not_archived(self):
        row=self.message('one',text='正在处理');task=self.state.admit(row)['task_id'];self.state.mark(row,'running')
        row2=self.message('two',text='等待子任务');parent=self.state.admit(row2)['task_id']
        self.state.track_external(parent,'hapi','session',baseline=0)
        self.state.mark(row2,'waiting');self.now[0]+=86401;self.state.archive_stale_conversations()
        self.assertFalse(self.state.get(task)['conversation_archived_at'])
        self.assertFalse(self.state.get(parent)['conversation_archived_at'])

    def test_system_and_legacy_continue_are_history_not_user_choices(self):
        for title in ['[系统唤醒] 复查工作','继续']:
            task=self.state.create(umo='g',owner='u',title=title,mode='normal')
            self.state.update(task['id'],status='blocked')
        with self.assertRaisesRegex(ValueError,'没有可继续'):
            self.state.admit(self.message('next',text='继续'))
        self.assertEqual(self.state.list(active=True),[])

    def test_unresolvable_choices_are_short_and_hide_ids(self):
        tasks=[self.state.create(umo='g',owner='u',title='工作'+str(i),mode='normal') for i in range(78)]
        with self.assertRaises(ValueError) as raised:self.state.admit(self.message('next',text='继续'))
        reply=str(raised.exception)
        self.assertLess(len(reply),180)
        self.assertNotIn('78',reply)
        self.assertNotIn(tasks[0]['id'],reply)
        self.assertNotIn('翻页',reply)

    def test_successful_resumption_is_not_kept_blocked_by_old_attempt(self):
        row=self.message('one',text='检查服务器');task=self.state.admit(row)['task_id']
        self.state.mark(row,'blocked','之前断网')
        follow=self.message('next',text='继续');self.state.admit(follow)
        self.assertNotEqual(self.state.get(task)['status'],'completed')
        self.state.mark(follow,'completed')
        self.assertEqual(self.state.get(task)['status'],'completed')
        self.assertEqual(self.state.item(row)['state'],'blocked')
        self.assertEqual(self.state.item(row)['error'],'之前断网')
        self.assertEqual(self.state.item(row)['superseded_by'],follow)


if __name__=='__main__':unittest.main()
