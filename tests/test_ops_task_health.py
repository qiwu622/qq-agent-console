"""Read-only health checks must cover real blocked QQ failures."""
import sqlite3
import unittest
import io
import json
import tempfile
from pathlib import Path

from infra.ops_guard.host_agent import task_upstream_checks, session_admission_check, bridge_session_checks
from infra.ops_guard.monitor import build_snapshot


class TaskHealthTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE tracked_tasks(mode,status,error,updated_at)')

    def tearDown(self):
        self.db.close()

    def insert(self, status, error, at, mode='server'):
        self.db.execute('INSERT INTO tracked_tasks VALUES (?,?,?,?)', (mode, status, error, at))

    def test_three_blocked_429s_make_admin_unhealthy_without_affecting_public(self):
        for at in [901, 902, 903]:
            self.insert('blocked', 'exceeded retry limit: 429 Too Many Requests', at)
        admin, public = task_upstream_checks(self.db, 1000)
        self.assertFalse(admin['ok'])
        self.assertTrue(public['ok'])

    def test_completed_response_resets_failure_streak(self):
        for at in [901, 902, 903]:
            self.insert('blocked', 'HTTP 503', at)
        self.insert('completed', '', 904)
        self.assertTrue(task_upstream_checks(self.db, 1000)[0]['ok'])

    def test_old_and_nontransport_blocks_do_not_mark_upstream_down(self):
        for at in [100, 101, 102]:
            self.insert('blocked', 'HTTP 429', at)
        for at in [901, 902, 903]:
            self.insert('blocked', '请补充图片', at)
        self.assertTrue(task_upstream_checks(self.db, 1000)[0]['ok'])

    def test_stale_pending_approval_cannot_be_hidden_by_active_heartbeat(self):
        d = {'active': True, 'activeAt': 1000000, 'thinking': True,
             'agentState': {'requests': {'r': {'createdAt': 600000, 'arguments': {'token': 'secret'}}}}}
        check = session_admission_check(d, 1000, 'admin')
        self.assertFalse(check['ok'])
        self.assertNotIn('secret', str(check))
        self.assertEqual(check['scopes'], [])  # One chat cannot disable all admin chats.

    def test_new_approval_or_settled_request_does_not_trigger_failover(self):
        for request in [{'createdAt': 990000}, {'createdAt': 600000, 'status': 'approved'}]:
            check = session_admission_check({'agentState': {'requests': {'r': request}}}, 1000, 'admin')
            self.assertTrue(check['ok'])

    def test_unknown_approval_age_is_not_reported_healthy(self):
        self.assertFalse(session_admission_check(
            {'agentState': {'requests': {'r': {}}}}, 1000, 'admin')['ok'])

    def test_stale_approval_is_reported_without_routing_other_chats_to_standby(self):
        state = {}
        check = session_admission_check({'agentState': {'requests': {'r': {}}}}, 1000, 'admin')
        host = {'name': 'test', 'reachable': True, 'checks': [check]}
        for at in range(3):
            snapshot = build_snapshot(state, [host], at)
        self.assertEqual(snapshot['primary_down'], {'admin': False, 'public': False})
        self.assertEqual(len(snapshot['incidents']), 1)

    def test_idle_or_archived_session_recovers(self):
        self.assertTrue(session_admission_check(
            {'active': False, 'thinking': False, 'agentState': {'requests': {}}}, 1000, 'admin')['ok'])

    def test_probe_reads_bound_sessions_and_isolates_realms(self):
        self.db.execute('CREATE TABLE chats(admin_session_id,public_session_id)')
        self.db.execute("INSERT INTO chats VALUES ('admin/sid','public-sid')")
        calls = []

        class Opener:
            def open(inner, request, timeout):
                calls.append(request)
                if request.full_url.endswith('/api/auth'):
                    return io.BytesIO(b'{"token":"private-bearer"}')
                if '/admin%2Fsid' in request.full_url:
                    return io.BytesIO(json.dumps({'session': {'agentState': {
                        'requests': {'r': {'createdAt': 600000}}}}}).encode())
                return io.BytesIO(b'{"session":{"agentState":{"requests":{}}}}')

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'config.json'
            path.write_text(json.dumps({
                'hapi_endpoint': 'http://admin', 'access_token': 'admin-secret',
                'public_hapi_endpoint': 'http://public', 'public_access_token': 'public-secret',
            }), encoding='utf-8')
            admin, public = bridge_session_checks(self.db, path, Opener(), 1000)
        self.assertFalse(admin['ok'])
        self.assertTrue(public['ok'])
        self.assertEqual([r.get_method() for r in calls], ['POST', 'GET', 'POST', 'GET'])
        self.assertEqual([r.full_url for r in calls],
                         ['http://admin/api/auth', 'http://admin/api/sessions/admin%2Fsid',
                          'http://public/api/auth', 'http://public/api/sessions/public-sid'])
        self.assertEqual(json.loads(calls[0].data)['accessToken'], 'admin-secret')
        self.assertEqual(json.loads(calls[2].data)['accessToken'], 'public-secret')
        self.assertNotIn('secret', str([admin, public]))
        self.assertNotIn('bearer', str([admin, public]))

    def test_bom_bridge_config_does_not_disable_both_healthy_lanes(self):
        self.db.execute('CREATE TABLE chats(admin_session_id,public_session_id)')
        self.db.execute("INSERT INTO chats VALUES ('admin-sid','public-sid')")
        calls = []

        class Opener:
            def open(inner, request, timeout):
                calls.append(request.full_url)
                if request.full_url.endswith('/api/auth'):
                    return io.BytesIO(b'{"token":"private-bearer"}')
                return io.BytesIO(b'{"session":{"agentState":{"requests":{}}}}')

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'config.json'
            path.write_text(json.dumps({
                'hapi_endpoint': 'http://admin', 'access_token': 'admin-secret',
                'public_hapi_endpoint': 'http://public', 'public_access_token': 'public-secret',
            }), encoding='utf-8-sig')
            checks = bridge_session_checks(self.db, path, Opener(), 1000)
        self.assertTrue(all(c['ok'] for c in checks), checks)
        self.assertEqual(len(calls), 4)
        state = {}
        for at in range(3):
            snapshot = build_snapshot(state, [{'name': 'test', 'reachable': True, 'checks': checks}], at)
        self.assertEqual(snapshot['primary_down'], {'admin': False, 'public': False})

    def test_unavailable_config_fails_closed_without_leaking_errors(self):
        checks = bridge_session_checks(self.db, 'missing-private-config.json', None, 1000)
        self.assertEqual(len(checks), 2)
        self.assertTrue(all(not c['ok'] for c in checks))
        self.assertNotIn('missing-private', str(checks))


if __name__ == '__main__':
    unittest.main()
