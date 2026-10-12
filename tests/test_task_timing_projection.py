import ast
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from infra.admin_panel.projection import LedgerProjection


class TimingProjection(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'bridge.db'
        with self.bridge() as db:
            for name in ('store.py','task_ledger.py','conversation_state.py'):
                tree = ast.parse((ROOT/'plugin/astrbot_plugin_codex_qq_bridge'/name).read_text(encoding='utf-8'))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr=='executescript' and isinstance(node.args[0], ast.Constant):
                        db.executescript(node.args[0].value)
            db.execute("INSERT INTO chats(umo,scope,peer_id,workspace_id,created_at,updated_at) VALUES('one','private','a','w',100,110)")
            db.execute("""INSERT INTO tracked_tasks(id,umo,owner,title,backend,mode,status,result,created_at,updated_at,activity_at,report_at)
                VALUES('t','one','a','calculate','hapi','normal','completed','391',100,110,110,110)""")
        self.projection = LedgerProjection(SimpleNamespace(bridge=self.bridge))

    @contextmanager
    def bridge(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def test_old_database_without_observation_table_keeps_unknown_metrics(self):
        with self.bridge() as db:
            db.execute('DROP TABLE task_runtime_observations')
        item = self.projection.tasks(task_id='t')
        self.assertEqual(item['timing']['source'], 'ledger')
        for name in ('firstTokenMs','modelCallCount','queueMs','executionMs','totalMs','toolCallCount'):
            self.assertIsNone(item['timing'][name], name)
        self.assertEqual(item['deliveryStatus'], 'unknown')

    def test_real_receipts_and_latest_profile_keep_separate_durations(self):
        snapshot = {'receivedAt':100,'executionStartedAt':101,'requestAcceptedAt':103,
                    'firstOutputObservedAt':104,'terminalObservedAt':109,'phase':'awaiting_delivery',
                    'runtimeSubmissionCount':1,'toolCallCount':2,'sharedRun':True,
                    'executionProfile':{'modelId':'real-model','runtimeModelId':'route-secret-free','harnessId':'codex','profileVersion':4}}
        with self.bridge() as db:
            db.execute('INSERT INTO task_runtime_observations VALUES(?,?,?,?,?)', ('t','r',json.dumps(snapshot),101,109))
            db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','final','hash','final','sent','[{\"message_id\":7}]',109)")
            db.execute("INSERT INTO task_receipts VALUES('t','qq_sent','m:final','final',110)")
        item = self.projection.tasks(task_id='t')
        timing = item['timing']
        self.assertEqual(item['assignedModel'], 'real-model')
        self.assertEqual(timing['queueMs'],1000)
        self.assertEqual(timing['preparationMs'],2000)
        self.assertEqual(timing['timeToFirstOutputMs'],1000)
        self.assertEqual(timing['executionMs'],8000)
        self.assertEqual(timing['deliveryMs'],1000)
        self.assertEqual(timing['totalMs'],10000)
        self.assertTrue(timing['sharedRun'])
        self.assertEqual(timing['phase'],'completed')
        self.assertIsNone(timing['modelCallCount'])
        self.assertIsNone(timing['firstTokenMs'])

    def test_result_without_verified_delivery_cannot_produce_total_or_delivery_duration(self):
        with self.bridge() as db:
            db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','final','hash','final','sent','',109)")
            db.execute("INSERT INTO task_receipts VALUES('t','qq_sent','m:final','final',110)")
        timing = self.projection.tasks(task_id='t')['timing']
        self.assertIsNone(timing['replyDeliveredAt'])
        self.assertIsNone(timing['totalMs'])
        self.assertIsNone(timing['deliveryMs'])

    def test_progress_receipt_does_not_claim_final_answer_delivered(self):
        with self.bridge() as db:
            db.execute("UPDATE tracked_tasks SET status='blocked',result='',error='Task failed: stream disconnected before completion: UPSTREAM_READ_TIMEOUT'")
            db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','short','hash','progress','sent','[{\"message_id\":7}]',109)")
        item = self.projection.tasks(task_id='t')
        self.assertEqual(item['deliveryStatus'], 'pending')
        self.assertEqual(item['diagnostic']['code'], 'UPSTREAM_READ_TIMEOUT')
        self.assertIn('结束', item['diagnostic']['summary'])
        self.assertIn('核对', item['diagnostic']['action'])
        self.assertIsNone(item['timing']['replyDeliveredAt'])

    def test_nonempty_receipt_without_a_message_id_is_still_unconfirmed(self):
        for receipt in ('[123]', '[{"transport":"acknowledged"}]',
                        '[{"message_id":12,"retcode":100}]', '[{"message_id":12},{"status":"failed"}]'):
            with self.subTest(receipt=receipt), self.bridge() as db:
                db.execute('DELETE FROM qq_reply_outbox')
                db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','final','hash','final','sent',?,109)", (receipt,))
            item = self.projection.tasks(task_id='t')
            self.assertEqual(item['deliveryStatus'], 'unknown')
            self.assertIsNone(item['timing']['replyDeliveredAt'])

    def test_uncertain_final_receipt_is_not_overridden_by_sent_progress(self):
        with self.bridge() as db:
            db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','short','hash','progress','sent','[{\"message_id\":7}]',108)")
            db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','final','hash2','final','unknown','',109)")
        item = self.projection.tasks(task_id='t')
        self.assertEqual(item['deliveryStatus'], 'unknown')
        self.assertEqual(item['diagnostic']['code'], 'DELIVERY_UNCONFIRMED')
        self.assertIn('不要重复发送', item['diagnostic']['action'])

    def test_verified_final_survives_an_earlier_failed_progress_send(self):
        with self.bridge() as db:
            db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','short','hash','progress','failed','',108)")
            db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','final','hash2','final','sent','[{\"message_id\":8}]',109)")
        item = self.projection.tasks(task_id='t')
        self.assertEqual(item['deliveryStatus'], 'delivered')
        self.assertEqual(item['deliveryReceipt']['messageId'], '8')
        self.assertIsNone(item['diagnostic'])

    def test_unrecognized_failure_gets_safe_generic_guidance(self):
        with self.bridge() as db:
            db.execute("UPDATE tracked_tasks SET status='blocked',result='',error=?", ('upstream password=do-not-disclose https://name:secret@example.org token body',))
        diagnostic = self.projection.tasks(task_id='t')['diagnostic']
        self.assertEqual(diagnostic['code'], 'EXECUTION_BLOCKED')
        self.assertNotIn('secret', json.dumps(diagnostic))
        self.assertNotIn('do-not-disclose', json.dumps(diagnostic))

    def test_retry_schedule_visible_without_fabricating_a_model_call(self):
        with self.bridge() as db:
            db.execute("UPDATE tracked_tasks SET status='running',result=''")
            db.execute('INSERT INTO task_runtime_observations VALUES(?,?,?,?,?)', ('t','r',json.dumps({
                'phase':'retrying','retryAttempt':1,'nextRetryAt':140,'runtimeSubmissionCount':1}),101,110))
        item = self.projection.tasks(task_id='t')
        self.assertEqual(item['timing']['phase'], 'retrying')
        self.assertEqual(item['timing']['retryAttempt'], 1)
        self.assertTrue(item['timing']['nextRetryAt'])
        self.assertIsNone(item['timing']['modelCallCount'])

    def test_overview_and_detail_agree_on_uncertain_and_verified_receipts(self):
        for status,kind,state,receipt,expected in [
            ('completed','progress','sent','[{"message_id":7}]','unknown'),
            ('completed','final','sent','[{"status":"failed"}]','unknown'),
            ('completed','final','sent','[{"message_id":8}]','delivered'),
            ('completed','final','failed','','failed'),
            ('interrupted','progress','sent','[{"message_id":7}]','pending'),
        ]:
            with self.subTest(status=status,kind=kind,state=state,receipt=receipt):
                with self.bridge() as db:
                    db.execute('DELETE FROM qq_reply_outbox')
                    db.execute('UPDATE tracked_tasks SET status=?',(status,))
                    db.execute("INSERT INTO qq_reply_outbox VALUES('one','t','m','r','hash',?,?,?,109)",(kind,state,receipt))
                summary=self.projection.task_summaries()[0]
                detail=self.projection.tasks(task_id='t')
                self.assertEqual(summary['deliveryStatus'],expected)
                for key in ('executionStatus','resultStatus','deliveryStatus'):
                    self.assertEqual(summary[key],detail[key])


if __name__ == '__main__': unittest.main()
