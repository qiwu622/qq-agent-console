"""Read-only chat controls use the real intake and isolated SQLite, never a model."""
import asyncio
import json
import unittest
from pathlib import Path

import test_group_concurrency as base


class ChatCommandTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit

    def message(self, number, text, sender='alice', group='123'):
        event = base.Event(number, text=text, sender=sender, group=group)
        event.unified_msg_origin = 'qq:GroupMessage:' + group if group else 'qq:FriendMessage:' + sender
        if not group:
            event.get_session_id = lambda: sender
        return event

    def task(self, title, status='running', owner='alice', umo='qq:GroupMessage:123'):
        state = self.plugin._conversation_state()
        row = state.create(umo=umo, owner=owner, title=title, mode='normal')
        return state.update(row['id'], status=status)

    def reply(self, event):
        return '\n'.join(getattr(component, 'text', '')
                         for chain in event.sent for component in chain.chain)

    def watch_store(self):
        from astrbot_plugin_codex_qq_bridge.desktop_watch_service import DesktopWatchStore
        store = self.plugin.desktop_watch_store = DesktopWatchStore(self.plugin.store.path,'admin',lambda:1000)
        self.plugin._managed_desktop_task = asyncio.create_task(asyncio.sleep(3600))
        self.tasks.append(self.plugin._managed_desktop_task)
        return store

    async def test_archived_work_is_hidden_by_default_but_kept_in_history(self):
        state = self.plugin._conversation_state()
        task = self.task('过期的旧工作', status='blocked')
        with state.db() as db:
            db.execute('UPDATE tracked_tasks SET created_at=1,activity_at=1 WHERE id=?', (task['id'],))
        current = self.message('archive-current', '我的任务')
        await self.submit(current)
        self.assertNotIn(task['id'], self.reply(current))
        self.assertIn('没有未完成', self.reply(current))
        history = self.message('archive-history', '最近任务')
        await self.submit(history)
        self.assertIn(task['id'], self.reply(history))
        self.assertIn('已转入历史', self.reply(history))
        self.assertEqual(state.get(task['id'])['status'], 'blocked')

    async def test_timetable_query_is_private_admin_only_and_never_runs_model(self):
        from unittest.mock import Mock
        self.plugin.timetable=Mock()
        self.plugin.timetable.status_text.return_value='课表状态\n今天已确认送达；后台未运行。'
        for number,group,sender in ((740,'123','admin'),(741,'','alice')):
            event=self.message(number,'课表状态',sender=sender,group=group)
            await asyncio.wait_for(self.plugin.bridge_all_messages(event),0.5)
            self.assertIn('管理员私聊',self.reply(event))
        self.plugin.timetable.status_text.assert_not_called()
        event=self.message(742,'课表状态',sender='admin',group='')
        await asyncio.wait_for(self.plugin.bridge_all_messages(event),0.5)
        self.assertIn('今天已确认送达',self.reply(event))
        self.plugin.timetable.status_text.assert_called_once_with(running=False)
        self.assertEqual(self.calls,[])

    async def test_timetable_query_does_not_become_pending_question_answer(self):
        from unittest.mock import Mock
        self.plugin.timetable=Mock();self.plugin.timetable.status_text.return_value='课表状态：待核对，不自动补发'
        future=asyncio.get_running_loop().create_future()
        self.plugin._pending_interactions['qq:FriendMessage:admin']={'sender_id':'admin','future':future}
        event=self.message(743,'/bot timetable',sender='admin',group='')
        await self.plugin.bridge_all_messages(event)
        self.assertIn('待核对',self.reply(event));self.assertFalse(future.done());self.assertEqual(self.calls,[])

    async def test_desktop_status_does_not_call_expired_registration_active(self):
        import uuid
        store=self.watch_store()
        row=store.register('qq:FriendMessage:admin',str(uuid.uuid4()),'过期工作',auto_resume=True,expires_at=1010)
        store.clock=lambda:1020
        event=self.message(720,'桌面监控状态',sender='admin',group='')
        await self.plugin.bridge_all_messages(event)
        reply=self.reply(event)
        self.assertIn('已到期',reply);self.assertNotIn('监控中',reply);self.assertNotIn('续接开启',reply)
        self.assertEqual(store.rows()[0]['state'],'watching');self.assertEqual(self.calls,[])

    async def test_desktop_status_prioritizes_open_work_over_recent_history(self):
        import uuid
        store=self.watch_store()
        store.register('qq:FriendMessage:admin',str(uuid.uuid4()),'较早的未完工作')
        for i in range(15):
            store.clock=lambda i=i:1001+i
            row=store.register('qq:FriendMessage:admin',str(uuid.uuid4()),'最近已结束'+str(i))
            store.update(row['id'],state='completed')
        event=self.message(721,'桌面监控状态',sender='admin',group='')
        await self.plugin.bridge_all_messages(event)
        self.assertIn('较早的未完工作',self.reply(event));self.assertIn('共 16 条',self.reply(event))
        self.assertEqual(self.calls,[])

    async def test_desktop_status_reports_unknown_receipts_without_leaking_other_window(self):
        import uuid
        store=self.watch_store();umo='qq:FriendMessage:admin'
        row=store.register(umo,str(uuid.uuid4()),'当前工作',auto_resume=True)
        store.register('other:FriendMessage:admin',str(uuid.uuid4()),'OTHER_PLATFORM_WORK')
        turn=str(uuid.uuid4());store.reserve_resume(row,turn);store.resume_result(row,turn,'unknown')
        store.update(row['id'],last_error='Bearer PRIVATE_ERROR_TOKEN')
        with store.db() as db:
            db.execute("INSERT INTO managed_desktop_notices VALUES(?,?,?,'sending','',1000)",(row['id'],'unknown','PRIVATE_NOTICE_BODY'))
        event=self.message(722,'桌面监控状态',sender='admin',group='')
        await self.plugin.bridge_all_messages(event)
        reply=self.reply(event)
        self.assertIn('等待连接恢复',reply);self.assertIn('续接待核对 1 次',reply);self.assertIn('通知待核对 1 条',reply)
        for value in ('OTHER_PLATFORM_WORK','PRIVATE_ERROR_TOKEN','PRIVATE_NOTICE_BODY'):self.assertNotIn(value,reply)
        self.assertEqual(self.calls,[])

    async def test_desktop_watch_controls_are_private_admin_only_and_local(self):
        from unittest.mock import Mock
        store = self.watch_store()
        store.register('qq:FriendMessage:admin','01a11410-3bd2-7152-9c22-8d67ab099c74','电脑当前工作',auto_resume=True)
        store.stop = Mock(wraps=store.stop)
        store.snapshot = Mock(wraps=store.snapshot)
        for number,group,sender in ((700,'123','admin'),(701,'','alice')):
            event = self.message(number,'停止桌面监控',sender=sender,group=group)
            await self.plugin.bridge_all_messages(event)
            self.assertIn('管理员私聊',self.reply(event))
        store.stop.assert_not_called()
        store.snapshot.assert_not_called()
        for number,text in ((702,'桌面监控状态'),(703,'停止桌面监控')):
            event = self.message(number,text,sender='admin',group='')
            await self.plugin.bridge_all_messages(event)
            self.assertIn('电脑当前工作' if number==702 else '已停止 1 项',self.reply(event))
        store.stop.assert_called_once_with('qq:FriendMessage:admin')
        self.assertEqual(self.calls,[])

    async def test_desktop_stop_also_cancels_legacy_monitor_in_same_private_chat(self):
        from unittest.mock import Mock
        store = self.plugin.desktop_watch_store = Mock()
        store.stop.return_value = 0
        mine, other = Mock(), Mock()
        mine.done.return_value = other.done.return_value = False
        self.plugin._desktop_monitors = {'qq:FriendMessage:admin\x00a':mine,'qq:FriendMessage:someone\x00b':other}
        event = self.message(704,'停止桌面监控',sender='admin',group='')
        await self.plugin.bridge_all_messages(event)
        mine.cancel.assert_called_once()
        other.cancel.assert_not_called()
        self.assertEqual(self.calls,[])

    async def test_desktop_status_does_not_claim_stopped_service_is_running(self):
        from unittest.mock import Mock
        store = self.watch_store()
        store.register('qq:FriendMessage:admin','01a11410-3bd2-7152-9c22-8d67ab099c74','保存的电脑工作',auto_resume=True)
        self.plugin._managed_desktop_task = Mock()
        self.plugin._managed_desktop_task.done.return_value = True
        event=self.message(705,'桌面监控状态',sender='admin',group='')
        await self.plugin.bridge_all_messages(event)
        self.assertIn('未运行',self.reply(event))
        self.assertNotIn('· 监控中',self.reply(event))

    async def test_current_tasks_does_not_hide_old_unfinished_task_behind_history(self):
        older = self.task('仍在处理的旧任务')
        for i in range(15):
            self.task('已经完成-' + str(i), 'completed')
        event = self.message(1, '当前任务')
        await self.plugin.bridge_all_messages(event)
        self.assertIn(older['id'], self.reply(event))
        self.assertNotIn('已经完成-', self.reply(event))
        self.assertEqual(self.calls, [])

    async def test_status_query_is_not_consumed_as_pending_question_answer(self):
        event = self.message(2, '任务进度')
        self.task('原始目标')
        self.plugin._pending_interactions[event.unified_msg_origin] = {'sender_id': 'alice'}
        consumed = []
        async def resolve(*args):
            consumed.append(args)
        self.plugin._resolve_interaction = resolve
        await self.plugin.bridge_all_messages(event)
        self.assertEqual(consumed, [])
        self.assertIn('原始目标', self.reply(event))

    async def test_codex_status_bypasses_busy_execution_slot(self):
        event = self.message(3, '/codex status')
        older = self.task('真正执行中的目标')
        queue = self.plugin._turn_queue
        ticket = queue.reserve(event.unified_msg_origin, 'alice', group=True)
        await queue.wait(ticket)
        try:
            request = self.submit(event)
            await asyncio.wait_for(asyncio.shield(request), 0.5)
            self.assertIn(older['id'], self.reply(event))
            self.assertEqual(self.calls, [])
        finally:
            queue.release(ticket)

    async def test_help_and_unknown_bot_command_do_not_create_tasks(self):
        self.plugin.config['group_live_inbox'] = True
        for number, text in enumerate(('机器人帮助', '/bot help', '/bot tyop', '/codex help'), 10):
            event = self.message(number, text)
            await asyncio.wait_for(self.submit(event), 0.5)
            self.assertIn('机器人使用帮助', self.reply(event))
        self.assertEqual(self.plugin._conversation_state().list(), [])
        self.assertEqual(self.calls, [])

    async def test_my_tasks_filter_owner_before_applying_limit(self):
        mine = self.task('我的较早任务')
        for i in range(8):
            self.task('其他人的任务-' + str(i), owner='bob')
        event = self.message(20, '我的任务')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn(mine['id'], self.reply(event))
        self.assertNotIn('其他人的任务', self.reply(event))
        self.assertIn('未完成 1 项', self.reply(event))

    async def test_group_and_normal_private_cannot_query_another_window(self):
        secret = self.task('另一个私聊目标', umo='qq:FriendMessage:private-owner')
        for number, group, sender in ((21, '123', 'admin'), (22, '', 'alice')):
            event = self.message(number, '任务详情 ' + secret['id'], sender=sender, group=group)
            await asyncio.wait_for(self.submit(event), 0.5)
            self.assertNotIn(secret['title'], self.reply(event))
            self.assertIn('没有找到', self.reply(event))

    async def test_admin_private_can_query_global_but_my_tasks_is_local(self):
        secret = self.task('另一个窗口目标', umo='qq:FriendMessage:private-owner')
        event = self.message(23, '任务详情 ' + secret['id'], sender='admin', group='')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn(secret['title'], self.reply(event))
        mine = self.message(24, '我的任务', sender='admin', group='')
        await asyncio.wait_for(self.submit(mine), 0.5)
        self.assertNotIn(secret['title'], self.reply(mine))

    async def test_task_detail_distinguishes_completion_from_unknown_delivery(self):
        task = self.task('已有结果但没有回执', 'completed')
        event = self.message(25, '任务详情 ' + task['id'])
        await self.plugin.bridge_all_messages(event)
        self.assertIn('已完成', self.reply(event))
        self.assertIn('尚无送达确认', self.reply(event))
        self.assertNotIn('QQ 已确认送达', self.reply(event))

    async def test_detail_requires_valid_final_receipt_not_progress_or_malformed_ack(self):
        task = self.task('核对送达')
        state = self.plugin._conversation_state()
        args = (task['umo'], task['id'], 'original')
        valid = json.dumps([{'transport': 'onebot', 'message_id': 123, 'status': 'ok'}])
        state.reserve_reply(*args, 'progress', 'progress text', 'progress')
        state.sent_reply(*args, 'progress', valid)
        event = self.message(26, '任务详情 ' + task['id'])
        await self.plugin.bridge_all_messages(event)
        self.assertIn('尚无送达确认', self.reply(event))
        state.reserve_reply(*args, 'final', 'final text', 'final')
        for number, receipt in enumerate(('{}', '{"message_id":true}', 'broken'), 27):
            state.sent_reply(*args, 'final', receipt)
            event = self.message(number, '任务详情 ' + task['id'])
            await self.plugin.bridge_all_messages(event)
            self.assertIn('送达结果待核对', self.reply(event))
        state.sent_reply(*args, 'final', valid)
        event = self.message(30, '任务详情 ' + task['id'])
        await self.plugin.bridge_all_messages(event)
        self.assertIn('QQ 已确认送达', self.reply(event))
        self.assertEqual(state.get(task['id'])['status'], 'running')

    async def test_queries_during_watch_do_not_consume_budget_or_change_goal(self):
        self.plugin.config['group_live_inbox'] = True
        state = self.plugin._conversation_state()
        umo = 'qq:GroupMessage:123'
        self.plugin.store.ensure_chat(umo, 'group', '123')
        root = self.plugin.store.add_message(umo=umo, message_id='root', sender_id='alice', sender_name='alice', sent_at=1, text='处理图片', attachments=[])
        task = state.admit(root)['task_id']
        before_watch = state.start_watch(umo, task, root)[0]
        before_task = state.get(task)
        for number, text in enumerate(('我的任务', '机器人帮助', '任务进度', '当前模型', '我的任务 2'), 40):
            event = self.message(number, text)
            event.message_obj.message = []  # The active follow-up watch admits this sender.
            await asyncio.wait_for(self.submit(event), 0.5)
            self.assertTrue(event.sent)
        self.assertEqual(state.backfill_watch(before_watch), [])
        self.assertEqual(state.watch_status(umo, task)[0]['received'], 0)
        self.assertEqual(state.get(task), before_task)
        self.assertEqual(len(state.rows(umo)), 1)

    async def test_old_queries_are_skipped_when_watch_starts_later(self):
        state = self.plugin._conversation_state()
        umo = 'qq:GroupMessage:123'
        self.plugin.store.ensure_chat(umo, 'group', '123')
        root = self.plugin.store.add_message(umo=umo, message_id='root', sender_id='alice', sender_name='alice', sent_at=1, text='处理图片', attachments=[])
        task = state.admit(root)['task_id']
        await self.plugin.bridge_all_messages(self.message(50, '当前任务'))
        watch = state.start_watch(umo, task, root)[0]
        self.assertEqual(state.backfill_watch(watch), [])
        self.assertEqual(state.watch_status(umo, task)[0]['received'], 0)

    async def test_duplicate_query_has_one_reply_and_no_model_turn(self):
        event = self.message(51, '当前任务')
        await self.plugin.bridge_all_messages(event)
        await self.plugin.bridge_all_messages(event)
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(self.calls, [])

    async def test_recent_tasks_includes_interruption_and_complete_history(self):
        task = self.task('上轮中断', 'interrupted')
        self.task('已完成记录', 'completed')
        event = self.message(52, '最近任务')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn('未完成 0 项', self.reply(event))
        self.assertIn('已中断', self.reply(event))
        self.assertIn(task['id'], self.reply(event))
        self.assertIn('已完成记录', self.reply(event))

    async def test_plain_request_mentions_status_without_becoming_control(self):
        event = self.message(53, '请开发一个机器人状态页面')
        request = self.submit(event)
        await asyncio.wait_for(self.entered.wait(), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(request.done())

    async def test_tasks_second_page_does_not_start_model(self):
        old = self.task('第七项旧目标')
        for i in range(6):
            self.task('新目标-' + str(i))
        event = self.message(60, '我的任务 2')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn(old['id'], self.reply(event))
        self.assertIn('第 2/2 页', self.reply(event))
        self.assertNotIn('新目标-', self.reply(event))
        self.assertEqual(self.calls, [])

    async def test_model_question_without_profile_is_explicitly_unknown_and_fast(self):
        event = self.message(61, '你是什么模型？')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn('尚无可核实的模型配置', self.reply(event))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.plugin._conversation_state().list(), [])

    async def test_invalid_or_out_of_range_pages_do_not_fall_into_model(self):
        self.task('一项目标')
        for number, text in enumerate(('我的任务 0', '/bot tasks -1', '当前任务 99999999'), 70):
            event = self.message(number, text)
            await asyncio.wait_for(self.submit(event), 0.5)
            self.assertIn('页码应从 1 开始', self.reply(event))
        event = self.message(74, '/bot mine 3')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn('1 项、1 页', self.reply(event))
        self.assertNotIn('没有未完成任务', self.reply(event))
        self.assertEqual(self.calls, [])

    async def test_recent_pagination_keeps_terminal_tasks_and_window_scope(self):
        old = self.task('较早完成记录', 'completed')
        for i in range(6):
            self.task('较新完成-' + str(i), 'completed')
        self.task('另一窗口私密目标', 'completed', umo='qq:FriendMessage:private-owner')
        event = self.message(75, '/bot recent 2')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn(old['id'], self.reply(event))
        self.assertIn('第 2/2 页', self.reply(event))
        self.assertNotIn('另一窗口私密目标', self.reply(event))
        self.assertIn('上一页：最近任务 1', self.reply(event))

    def profiles(self):
        directory = Path(self.plugin.store.path).parent / 'admin-panel'
        directory.mkdir(exist_ok=True)
        values = {scope: dict(version=5, harnessId='codex', providerId='qa-provider',
                              modelId=scope+'-model-fixture', reasoningEffort='low') for scope in ('admin', 'public')}
        (directory/'runtime-profiles.json').write_text(json.dumps(dict(nativeProviderId='qa-provider', profiles=values)), encoding='utf-8')
        return directory, values

    async def test_model_scope_is_public_even_when_admin_queries_in_group(self):
        directory, profiles = self.profiles()
        (directory/'applied-public.json').write_text(json.dumps(dict(profileVersion=5, **{k:v for k,v in profiles['public'].items() if k!='version'},
                                                                 sessionId='PRIVATE_SESSION_ID', token='SECRET_NOT_FOR_REPLY')), encoding='utf-8')
        event = self.message(76, '/bot model', sender='admin')
        await asyncio.wait_for(self.submit(event), 0.5)
        answer = self.reply(event)
        self.assertIn('公共执行范围', answer)
        self.assertIn('public-model-fixture', answer)
        self.assertIn('最近确认与当前配置一致', answer)
        for private in ('admin-model-fixture', 'PRIVATE_SESSION_ID', 'SECRET_NOT_FOR_REPLY'):
            self.assertNotIn(private, answer)
        private = self.message(77, '当前模型', sender='admin', group='')
        await asyncio.wait_for(self.submit(private), 0.5)
        self.assertIn('管理员执行范围', self.reply(private))
        self.assertIn('admin-model-fixture', self.reply(private))
        self.assertIn('尚无执行端确认记录', self.reply(private))
        self.assertEqual(self.calls, [])

    async def test_old_execution_ack_is_not_presented_as_current_configuration(self):
        directory, _ = self.profiles()
        (directory/'applied-public.json').write_text(json.dumps(dict(profileVersion=4, harnessId='codex',
            providerId='old-provider', modelId='old-model')), encoding='utf-8')
        before = {p.name:p.read_bytes() for p in directory.iterdir()}
        event = self.message(78, '你是哪个模型？')
        await asyncio.wait_for(self.submit(event), 0.5)
        answer = self.reply(event)
        self.assertIn('新轮次配置 v5', answer)
        self.assertIn('最近一次执行端确认 v4', answer)
        self.assertIn('当前配置尚无匹配的执行确认', answer)
        self.assertNotIn('最近确认与当前配置一致', answer)
        self.assertEqual(before, {p.name:p.read_bytes() for p in directory.iterdir()})

    async def test_broken_model_metadata_produces_unknown_without_model_fallback(self):
        directory, _ = self.profiles()
        (directory/'runtime-profiles.json').write_text('SECRET_CORRUPT_CONFIG', encoding='utf-8')
        event = self.message(79, '当前模型')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn('模型配置暂不可读', self.reply(event))
        self.assertNotIn('SECRET_CORRUPT_CONFIG', self.reply(event))
        self.profiles()
        (directory/'applied-public.json').write_text('[]', encoding='utf-8')
        event = self.message(80, '当前模型')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn('最近一次执行确认暂不可读', self.reply(event))
        self.assertIn('public-model-fixture', self.reply(event))
        self.assertEqual(self.calls, [])

    async def test_desktop_mode_does_not_claim_server_model_is_desktop_model(self):
        self.profiles()
        event = self.message(81, '当前模型', sender='admin', group='')
        self.plugin.store.ensure_chat(event.unified_msg_origin, 'private', 'admin')
        self.plugin.store.set_mode(event.unified_msg_origin, 'pc_admin')
        await asyncio.wait_for(self.submit(event), 0.5)
        self.assertIn('尚无可核实的桌面模型配置', self.reply(event))
        self.assertNotIn('admin-model-fixture', self.reply(event))

    async def test_combined_model_question_and_work_request_is_not_truncated(self):
        event = self.message(82, '你是什么模型，顺便帮我计算 17×23')
        request = self.submit(event)
        await asyncio.wait_for(self.entered.wait(), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(request.done())
