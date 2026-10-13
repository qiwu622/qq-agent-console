"""Knowledge writes and their receipts commit together in the bridge database."""
import asyncio
import json
import unittest
from unittest.mock import patch

import test_admin_panel as base
from infra.admin_panel.app import PREFIX
from infra.admin_panel.state import PanelState


class KnowledgeSaveRecoveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.PanelTests.asyncSetUp
    asyncTearDown = base.PanelTests.asyncTearDown
    login = base.PanelTests.login
    mutate = base.PanelTests.mutate

    def draft(self, request_id='knowledge-create-0001', **changes):
        return dict(title='可恢复资料', content='已核对的原始内容', kind='snippet',
                    scope='global', tags=['test'], requestId=request_id, **changes)

    async def create(self, request_id='knowledge-create-0001'):
        response, first = await self.mutate('POST', '/knowledge', self.draft(request_id))
        self.assertEqual(response.status, 200)
        return first.get('entry', first)

    async def test_lost_create_response_returns_same_entry_without_duplicate_write(self):
        await self.login()
        first = await self.create()
        response, result = await self.mutate('POST', '/knowledge', self.draft())
        self.assertEqual(response.status, 200, result)
        self.assertEqual(result['entry']['id'], first['id'])
        with self.panel.state.bridge() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM knowledge_entries').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0], 1)

    async def test_lost_update_response_does_not_increment_version_twice(self):
        await self.login()
        first = await self.create()
        draft = self.draft('knowledge-update-0001', expectedVersion=1)
        draft['content'] = '更新后的内容'
        response, changed = await self.mutate('PUT', '/knowledge/' + first['id'], draft)
        self.assertEqual(response.status, 200)
        response, retry = await self.mutate('PUT', '/knowledge/' + first['id'], draft)
        self.assertEqual(response.status, 200, retry)
        self.assertEqual(retry['version'], 2)
        self.assertEqual(retry, changed)

    async def test_lost_delete_response_remains_confirmable_after_row_is_gone(self):
        await self.login()
        first = await self.create()
        draft = dict(requestId='knowledge-delete-0001', expectedVersion=1)
        response, removed = await self.mutate('DELETE', '/knowledge/' + first['id'], draft)
        self.assertEqual(response.status, 200)
        response, retry = await self.mutate('DELETE', '/knowledge/' + first['id'], draft)
        self.assertEqual(response.status, 200, retry)
        self.assertEqual(retry, removed)
        response = await self.client.get(PREFIX + '/knowledge-saves/' + draft['requestId'])
        self.assertEqual(response.status, 200)
        self.assertTrue((await response.json())['deleted'])

    async def test_response_failure_after_commit_can_be_reconciled_read_only(self):
        await self.login()
        with patch.object(self.panel, 'audit', side_effect=RuntimeError('injected response loss')):
            response, _ = await self.mutate('POST', '/knowledge', self.draft())
        self.assertEqual(response.status, 500)
        response = await self.client.get(PREFIX + '/knowledge-saves/knowledge-create-0001')
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())['entry']['content'], '已核对的原始内容')

    async def test_original_receipt_survives_restart_and_later_edit(self):
        await self.login()
        first = await self.create()
        draft = self.draft('knowledge-update-later', expectedVersion=1)
        draft['content'] = '后来的修改'
        await self.mutate('PUT', '/knowledge/' + first['id'], draft)
        self.panel.state = PanelState(self.root/'panel', self.db)
        response = await self.client.get(PREFIX + '/knowledge-saves/knowledge-create-0001')
        receipt = await response.json()
        self.assertEqual(response.status, 200)
        self.assertEqual(receipt['entry']['content'], '已核对的原始内容')
        self.assertEqual(receipt['version'], 1)
        self.assertEqual(receipt['currentVersion'], 2)
        response, retry = await self.mutate('POST', '/knowledge', self.draft())
        self.assertEqual(response.status, 200)
        self.assertEqual(retry, receipt)
        self.assertEqual(self.panel.ledger.knowledge_entry(first['id'])['content'], '后来的修改')

    async def test_same_id_cannot_change_body_target_or_operation(self):
        await self.login()
        first = await self.create()
        for method, target, draft in (
            ('POST', '/knowledge', {**self.draft(), 'content': '不应被写入'}),
            ('PUT', '/knowledge/' + first['id'], self.draft(expectedVersion=1)),
            ('DELETE', '/knowledge/' + first['id'], dict(requestId='knowledge-create-0001', expectedVersion=1)),
        ):
            response, result = await self.mutate(method, target, draft)
            self.assertEqual(response.status, 409)
            self.assertEqual(result['error']['code'], 'IDEMPOTENCY_CONFLICT')
        self.assertEqual(self.panel.ledger.knowledge_entry(first['id'])['version'], 1)

    async def test_receipt_failure_rolls_back_create_update_and_delete(self):
        await self.login()
        first = await self.create()
        with self.panel.state.bridge(writable=True) as db:
            db.execute("CREATE TRIGGER reject_knowledge_receipt BEFORE INSERT ON panel_knowledge_receipts BEGIN SELECT RAISE(ABORT, 'injected'); END")
        for method, path, payload in (
            ('POST', '/knowledge', {**self.draft('knowledge-atomic-create'), 'title': '不能留下的条目'}),
            ('PUT', '/knowledge/' + first['id'], self.draft('knowledge-atomic-update', expectedVersion=1)),
            ('DELETE', '/knowledge/' + first['id'], dict(requestId='knowledge-atomic-delete', expectedVersion=1)),
        ):
            response, _ = await self.mutate(method, path, payload)
            self.assertNotEqual(response.status, 200)
            self.assertEqual(self.panel.ledger.knowledge_entry(first['id'])['version'], 1)
            with self.panel.state.bridge() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM knowledge_entries').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT count(*) FROM panel_knowledge_receipts').fetchone()[0], 1)

    async def test_concurrent_duplicates_have_one_version_and_one_receipt(self):
        await self.login()
        results = await asyncio.gather(*(self.mutate('POST', '/knowledge', self.draft()) for _ in range(4)))
        self.assertEqual([response.status for response, _ in results], [200]*4)
        self.assertEqual(len({result['id'] for _, result in results}), 1)
        with self.panel.state.bridge() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM panel_knowledge_receipts').fetchone()[0], 1)

    async def test_auth_missing_ids_and_legacy_clients_preserve_contract(self):
        response = await self.client.get(PREFIX + '/knowledge-saves/knowledge-auth-0001')
        self.assertEqual(response.status, 401)
        await self.login()
        response, _ = await self.mutate('POST', '/knowledge', self.draft(), csrf=False)
        self.assertEqual(response.status, 403)
        for invalid in ('', 'short', 42, 'x'*161):
            response, _ = await self.mutate('POST', '/knowledge', self.draft(invalid))
            self.assertEqual(response.status, 400)
        response = await self.client.get(PREFIX + '/knowledge-saves/knowledge-missing-0001')
        self.assertEqual((await response.json())['error']['code'], 'SAVE_UNKNOWN')
        with self.panel.state.bridge() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='panel_knowledge_receipts'").fetchone())
        legacy = self.draft(); legacy.pop('requestId')
        response, entry = await self.mutate('POST', '/knowledge', legacy)
        self.assertEqual(response.status, 200)
        self.assertIn('content', entry)
        self.assertNotIn('requestId', entry)
        response, deleted = await self.mutate('DELETE', '/knowledge/' + entry['id'], dict(expectedVersion=1))
        self.assertEqual(deleted, dict(id=entry['id'], success=True))
        self.panel.connections.hapi.assert_not_called()
