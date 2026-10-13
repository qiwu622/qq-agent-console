"""Only verified network failures may cause a single durable continue message."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from test_desktop_codex_bridge import MODULE as bridge, make_service, THREAD_ID

TURN = '01a1335a-52f5-7f91-9e5d-c127fd2bcdc3'
REQUEST = 'ae0f15c2-90d5-4b9b-a1ea-c6ff1e01c046'


class NetworkResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = make_service()
        self.service.resume_path = Path(self.tmp.name) / 'resume.db'
        self.service.desktop_client = mock.Mock()
        self.snapshot = {'status_known': True, 'status_source': 'desktop_app', 'active': False,
                         'turn_id': TURN, 'turn_status': 'failed', 'network_retryable': True,
                         'pending_approval_count': 0}
        self.service.thread_status = mock.Mock(side_effect=lambda _: dict(self.snapshot))

    def resume(self, request=REQUEST):
        return self.service.resume_network_turn(THREAD_ID, TURN, request)

    def test_only_explicit_failed_network_evidence_is_retryable(self):
        for code in ('ResponseStreamDisconnected', 'ResponseStreamConnectionFailed'):
            self.assertTrue(bridge.network_failure('failed', {'codexErrorInfo': code}))
            self.assertFalse(bridge.network_failure('interrupted', {'codexErrorInfo': code}))
        for code in ('UsageLimitExceeded', 'Unauthorized', 'SandboxError'):
            self.assertFalse(bridge.network_failure('failed', {'codexErrorInfo': code,
                'message': 'stream disconnected before completion'}))
        self.assertFalse(bridge.network_failure('failed', {'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode': 429}}}))
        self.assertTrue(bridge.network_failure('failed', {'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode': 503}}}))
        self.assertFalse(bridge.network_failure('failed', 'generic unknown failure'))

    def test_success_is_persistent_and_duplicate_request_never_sends_again(self):
        self.service.desktop_client.call_tool.return_value = {'sent': True}
        first = self.resume()
        self.assertEqual(first['status'], 'confirmed')
        self.assertEqual(self.resume()['status'], 'confirmed')
        self.assertEqual(self.resume('be0f15c2-90d5-4b9b-a1ea-c6ff1e01c046')['status'], 'confirmed')
        self.assertEqual(self.service.desktop_client.call_tool.call_count, 1)
        restarted = make_service()
        restarted.resume_path = self.service.resume_path
        restarted.desktop_client = mock.Mock()
        self.assertEqual(restarted.resume_network_turn(THREAD_ID, TURN, REQUEST)['status'], 'confirmed')
        restarted.desktop_client.call_tool.assert_not_called()

    def test_unknown_send_remains_unknown_without_replaying_after_restart(self):
        self.service.desktop_client.call_tool.side_effect = bridge.BridgeError('connection lost after send')
        self.assertEqual(self.resume()['status'], 'unknown')
        self.assertEqual(self.resume()['status'], 'unknown')
        self.assertEqual(self.service.desktop_client.call_tool.call_count, 1)

    def test_active_completed_interrupted_unknown_and_approval_states_never_send(self):
        variants = ({'active': True}, {'turn_status': 'completed'}, {'turn_status': 'interrupted'},
                    {'status_known': False}, {'status_source': 'history_only'}, {'network_retryable': False},
                    {'pending_approval_count': 1}, {'turn_id': 'changed-turn'})
        for change in variants:
            with self.subTest(change=change):
                old = dict(self.snapshot); self.snapshot.update(change)
                self.assertEqual(self.resume()['status'], 'skipped')
                self.snapshot = old
        self.service.desktop_client.call_tool.assert_not_called()

    def test_new_turn_before_dispatch_cancels_reserved_resume(self):
        self.service.thread_status.side_effect = [dict(self.snapshot), {**self.snapshot, 'active': True, 'turn_id': 'new'}]
        self.assertEqual(self.resume()['status'], 'skipped')
        self.service.desktop_client.call_tool.assert_not_called()


if __name__ == '__main__':
    unittest.main()
