import asyncio
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from datetime import datetime
from unittest.mock import AsyncMock
from types import SimpleNamespace

spec=importlib.util.spec_from_file_location('timetable',Path(__file__).resolve().parents[1]/'plugin/astrbot_plugin_codex_qq_bridge/timetable.py')
mod=importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class TimetableTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.job={'id':'semester','umo':'bot:GroupMessage:123','start_date':'2026-09-07',
            'end_date':'2027-01-01','enabled':True,'time':'07:00',
            'overrides':{'2026-09-20':1,'2026-09-24':None},
            'courses':[{'weekday':1,'weeks':list(range(1,13)),'period':'1–2','name':'操作系统','location':'2教515'},
                       {'weekday':2,'weeks':list(range(1,11)),'period':'5–8','name':'Linux','location':'实训502'}]}
        (self.root/'timetables.json').write_text(json.dumps([self.job]),encoding='utf8')
        self.send=AsyncMock(return_value='456')
        self.lookup=AsyncMock(return_value=None)
        self.engine=mod.TimetableScheduler(self.root/'bridge.db',self.root/'timetables.json',self.send,self.lookup)

    def tearDown(self):self.tmp.cleanup()
    def at(self,value):return datetime.fromisoformat(value).replace(tzinfo=mod.TZ)

    async def test_wrong_delay_incident_and_week_advances(self):
        await self.engine.tick(self.at('2026-09-22T06:59:59'))
        self.send.assert_not_awaited()
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        text=self.send.await_args.args[1]
        self.assertIn('2026-09-22',text);self.assertIn('第3周',text)
        self.assertIn('1–2节 操作系统｜2教515',text)
        await self.engine.tick(self.at('2026-09-23T07:00:00'))
        self.assertEqual(self.send.await_count,2)
        self.assertIn('Linux',self.send.await_args.args[1])

    async def test_restart_and_concurrent_ticks_do_not_duplicate(self):
        await asyncio.gather(self.engine.tick(self.at('2026-09-22T08:00:00')),self.engine.tick(self.at('2026-09-22T08:00:00')))
        restarted=mod.TimetableScheduler(self.root/'bridge.db',self.root/'timetables.json',self.send,self.lookup)
        await restarted.tick(self.at('2026-09-22T09:00:00'))
        self.assertEqual(self.send.await_count,1)
        with self.engine._db() as db:
            self.assertEqual(tuple(db.execute('select status,receipt from timetable_deliveries').fetchone()),('sent','456'))

    async def test_uncertain_send_is_reconciled_without_resend(self):
        self.send.side_effect=TimeoutError('lost receipt')
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        self.lookup.return_value='789'
        restarted=mod.TimetableScheduler(self.root/'bridge.db',self.root/'timetables.json',self.send,self.lookup)
        await restarted.tick(self.at('2026-09-22T08:00:00'))
        self.assertEqual(self.send.await_count,1)
        with self.engine._db() as db:
            self.assertEqual(tuple(db.execute('select status,receipt from timetable_deliveries').fetchone()),('sent','789'))

    async def test_unknown_receipt_never_replays_and_next_day_continues(self):
        self.send.side_effect=TimeoutError()
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        await self.engine.tick(self.at('2026-09-22T12:00:00'))
        self.assertEqual(self.send.await_count,1)
        self.send.side_effect=None
        await self.engine.tick(self.at('2026-09-23T07:00:00'))
        self.assertEqual(self.send.await_count,2)

    async def test_school_override_and_week_ranges(self):
        await self.engine.tick(self.at('2026-09-20T07:00:00'))
        self.assertIn('调课按周二',self.send.await_args.args[1]);self.assertIn('第2周',self.send.await_args.args[1])
        await self.engine.tick(self.at('2026-09-24T07:00:00'))
        self.assertEqual(self.send.await_count,1)
        await self.engine.tick(self.at('2026-12-01T07:00:00'))
        self.assertNotIn('操作系统',self.send.await_args.args[1])

    async def test_no_historical_bulk_replay_or_disabled_jobs(self):
        await self.engine.tick(self.at('2026-09-25T09:00:00'))
        self.assertEqual(self.send.await_count,1)
        self.job['enabled']=False
        (self.root/'timetables.json').write_text(json.dumps([self.job]),encoding='utf8')
        await self.engine.tick(self.at('2026-09-28T07:00:00'))
        self.assertEqual(self.send.await_count,1)

    def test_ambiguous_policy_course_is_explicit(self):
        self.job['review_from_week']=10
        result=mod.render_timetable(self.job,self.at('2026-11-10T07:00:00').date())
        self.assertIn('待核对',result)

    async def test_offline_before_send_retries_after_platform_recovers(self):
        self.engine.prepare=AsyncMock(side_effect=[ConnectionError(),None])
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        self.send.assert_not_awaited()
        await self.engine.tick(self.at('2026-09-22T07:00:30'))
        self.send.assert_awaited_once()

    async def test_onebot_target_and_receipt_match_only_own_exact_message(self):
        api=SimpleNamespace(call_action=AsyncMock(side_effect=[{'user_id':999},{'message_id':321}]))
        context=SimpleNamespace(get_platform_inst=lambda name:SimpleNamespace(get_client=lambda:SimpleNamespace(api=api)))
        transport=mod.OneBotTimetableTransport(context)
        await transport.prepare('bot:GroupMessage:123')
        self.assertEqual(await transport.send('bot:GroupMessage:123','course'),321)
        self.assertEqual(api.call_action.await_args.kwargs['group_id'],123)
        self.assertEqual(api.call_action.await_args.args[0],'send_group_msg')
        msg=lambda uid,mid,text:{'user_id':uid,'message_id':mid,'message':[{'type':'text','data':{'text':text}}]}
        api.call_action.side_effect=[{'user_id':999},{'messages':[msg(1,1,'course'),msg(999,2,'old course'),msg(999,3,'course')]}]
        self.assertEqual(await transport.lookup('bot:GroupMessage:123','course'),'3')

    async def test_startup_after_interrupted_send_does_not_repeat(self):
        self.send.side_effect=asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.engine.tick(self.at('2026-09-22T07:00:00'))
        restarted=mod.TimetableScheduler(self.root/'bridge.db',self.root/'timetables.json',self.send,self.lookup)
        await restarted.tick(self.at('2026-09-22T08:00:00'))
        self.assertEqual(self.send.await_count,1)

    async def test_invalid_send_receipts_remain_uncertain(self):
        for i,receipt in enumerate((True,{'message_id':123},2.5,'   ',0,'0')):
            with self.subTest(receipt=receipt):
                send=AsyncMock(return_value=receipt)
                engine=mod.TimetableScheduler(self.root/f'invalid-send-{i}.db',self.root/'timetables.json',send,self.lookup)
                await engine.tick(self.at('2026-09-22T07:00:00'))
                await engine.tick(self.at('2026-09-22T08:00:00'))
                with engine._db() as db:self.assertEqual(db.execute('SELECT status FROM timetable_deliveries').fetchone()[0],'uncertain')
                self.assertEqual(send.await_count,1)

    async def test_invalid_history_receipts_do_not_confirm_or_resend(self):
        self.send.side_effect=TimeoutError()
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        for receipt in (True,{'ok':True},2.5,'   ',0,'0'):
            self.lookup.return_value=receipt
            await self.engine.tick(self.at('2026-09-22T08:00:00'))
            with self.engine._db() as db:self.assertEqual(db.execute('SELECT status FROM timetable_deliveries').fetchone()[0],'uncertain')
        self.assertEqual(self.send.await_count,1)

    async def test_invalid_job_does_not_disable_other_schedules(self):
        bad={**self.job,'id':'broken','time':'99:99'}
        (self.root/'timetables.json').write_text(json.dumps([bad,self.job]),encoding='utf8')
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        self.send.assert_awaited_once()
        with self.engine._db() as db:self.assertEqual(db.execute('SELECT schedule_id FROM timetable_deliveries').fetchone()[0],'semester')

    async def test_duplicate_schedule_ids_fail_closed_per_id(self):
        duplicate={**self.job,'id':'duplicate'}
        (self.root/'timetables.json').write_text(json.dumps([duplicate,self.job,{**duplicate,'umo':'bot:FriendMessage:456'}]),encoding='utf8')
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        self.send.assert_awaited_once()
        with self.engine._db() as db:self.assertEqual(db.execute('SELECT schedule_id FROM timetable_deliveries').fetchone()[0],'semester')

    async def test_string_disabled_flag_does_not_send(self):
        self.job['enabled']='false'
        (self.root/'timetables.json').write_text(json.dumps([self.job]),encoding='utf8')
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        self.send.assert_not_awaited()

    async def test_transport_ignores_boolean_and_malformed_message_ids(self):
        api=SimpleNamespace(call_action=AsyncMock())
        context=SimpleNamespace(get_platform_inst=lambda _:SimpleNamespace(get_client=lambda:SimpleNamespace(api=api)))
        transport=mod.OneBotTimetableTransport(context)
        for result in ({'message_id':True},{'message_id':321,'retcode':1},{'message_id':321,'status':'failed'}):
            api.call_action.return_value=result
            self.assertIsNone(await transport.send('bot:GroupMessage:123','course'))
        msg=lambda mid:{'user_id':999,'message_id':mid,'message':[{'type':'text','data':{'text':'course'}}]}
        api.call_action.side_effect=[{'user_id':999},{'messages':[msg(True),msg({'invalid':1}),msg('   '),msg(-456)]}]
        self.assertEqual(await transport.lookup('bot:GroupMessage:123','course'),'-456')

    def test_status_query_distinguishes_calendar_without_sending(self):
        before=self.engine.status_snapshot(self.at('2026-09-22T06:59:00'))
        self.assertEqual(before['items'][0]['todayStatus'],'upcoming')
        due=self.engine.status_snapshot(self.at('2026-09-22T07:00:00'))
        self.assertEqual(due['items'][0]['todayStatus'],'pending')
        off=self.engine.status_snapshot(self.at('2026-09-24T07:00:00'))
        self.assertEqual(off['items'][0]['todayStatus'],'not_scheduled')
        text=self.engine.status_text(running=False,now=self.at('2026-09-22T06:59:00'))
        self.assertIn('后台：未运行',text);self.assertIn('还未到发送时间',text)
        self.assertIn('北京时间',text);self.assertNotIn(self.job['umo'],text)
        self.send.assert_not_awaited();self.lookup.assert_not_awaited()
        with self.engine._db() as db:self.assertEqual(db.execute('SELECT count(*) FROM timetable_deliveries').fetchone()[0],0)

    async def test_status_query_reports_only_confirmed_receipts(self):
        self.send.side_effect=TimeoutError()
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        view=self.engine.status_snapshot(self.at('2026-09-22T08:00:00'))
        self.assertEqual(view['items'][0]['todayStatus'],'uncertain')
        self.assertFalse(view['items'][0]['receiptConfirmed'])
        self.lookup.return_value='789';await self.engine.tick(self.at('2026-09-22T08:00:00'))
        view=self.engine.status_snapshot(self.at('2026-09-22T08:00:00'))
        self.assertEqual(view['items'][0]['todayStatus'],'sent');self.assertTrue(view['items'][0]['receiptConfirmed'])
        self.assertIn('今天已确认送达',self.engine.status_text(running=True,now=self.at('2026-09-22T08:00:00')))
        with self.engine._db() as db:db.execute("UPDATE timetable_deliveries SET receipt=''")
        self.assertEqual(self.engine.status_snapshot(self.at('2026-09-22T08:00:00'))['items'][0]['todayStatus'],'uncertain')
        self.assertNotIn('操作系统',json.dumps(view,ensure_ascii=False));self.assertNotIn(self.job['umo'],json.dumps(view))
        self.assertEqual(self.send.await_count,1)

    def test_status_query_explains_invalid_and_disabled_entries(self):
        jobs=[{**self.job,'id':'broken','time':'99:99'},{**self.job,'enabled':False}]
        (self.root/'timetables.json').write_text(json.dumps(jobs),encoding='utf8')
        view=self.engine.status_snapshot(self.at('2026-09-22T08:00:00'))
        self.assertEqual([x['todayStatus'] for x in view['items']],['invalid','disabled'])
        (self.root/'timetables.json').write_text('{broken',encoding='utf8')
        self.assertFalse(self.engine.status_snapshot()['available'])
        self.assertIn('尚未核实',self.engine.status_text(running=True))
        self.send.assert_not_awaited()

    async def test_status_query_does_not_attribute_old_target_delivery_to_new_target(self):
        await self.engine.tick(self.at('2026-09-22T07:00:00'))
        self.job['umo']='bot:FriendMessage:456'
        (self.root/'timetables.json').write_text(json.dumps([self.job]),encoding='utf8')
        view=self.engine.status_snapshot(self.at('2026-09-22T08:00:00'))
        self.assertEqual(view['items'][0]['todayStatus'],'target_changed')
        self.assertFalse(view['items'][0]['receiptConfirmed'])
        self.assertEqual(self.send.await_count,1)


if __name__=='__main__':unittest.main()
