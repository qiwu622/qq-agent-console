"""Lost HTTP responses must not duplicate or reapply provider configuration."""
import unittest
from concurrent.futures import ThreadPoolExecutor

import test_admin_panel as base
from infra.admin_panel.state import PanelState
from infra.admin_panel.app import PREFIX


class ProviderSaveRecoveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.PanelTests.asyncSetUp
    asyncTearDown = base.PanelTests.asyncTearDown
    login = base.PanelTests.login
    mutate = base.PanelTests.mutate

    def draft(self, **changes):
        return dict(label='Recovery provider', protocol='anthropic',
                    baseUrl='https://api.anthropic.com', apiKey='test-recovery-secret',
                    requestId='provider-create-0001', **changes)

    async def test_create_retry_survives_restart_without_duplicate(self):
        await self.login()
        draft = self.draft()
        response, first = await self.mutate('POST', '/providers', draft)
        self.assertEqual(response.status, 200)
        self.panel.state = PanelState(self.root/'panel', self.db)
        self.panel.state.recover()
        response, retried = await self.mutate('POST', '/providers', draft)
        self.assertEqual(response.status, 200)
        self.assertEqual(retried, first)
        self.assertEqual(len(self.panel.state.list('provider')), 2)
        response = await self.client.get(PREFIX+'/provider-saves/'+draft['requestId'])
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), first)

    async def test_update_retry_returns_receipt_without_reapplying(self):
        await self.login()
        _, provider = await self.mutate('POST', '/providers', self.draft())
        url = '/providers/'+provider['id']
        patch = dict(label='Updated', expectedVersion=1, requestId='provider-update-0001')
        response, first = await self.mutate('PUT', url, patch)
        self.assertEqual(response.status, 200)
        response, current = await self.mutate('PUT', url, dict(label='Newer edit', expectedVersion=2))
        self.assertEqual(response.status, 200)
        response, retried = await self.mutate('PUT', url, patch)
        self.assertEqual(response.status, 200)
        self.assertEqual(retried, first)
        self.assertEqual(self.panel.state.get('provider', provider['id']), current)

    async def test_request_id_cannot_change_payload_secret_or_target(self):
        await self.login()
        draft = self.draft()
        _, provider = await self.mutate('POST', '/providers', draft)
        for changes in ({'label':'Changed'}, {'apiKey':'another-secret'}, {'baseUrl':'https://other.example/v1'}):
            with self.subTest(changes=list(changes)):
                response, result = await self.mutate('POST', '/providers', {**draft, **changes})
                self.assertEqual(response.status, 409)
                self.assertEqual(result['error']['code'], 'IDEMPOTENCY_CONFLICT')
        response, _ = await self.mutate('PUT', '/providers/'+provider['id'], {**draft, 'expectedVersion':1})
        self.assertEqual(response.status, 409)
        self.assertEqual(len(self.panel.state.list('provider')), 2)
        self.assertEqual(self.panel.state.secret(provider['id']), draft['apiKey'])

    async def test_receipts_require_auth_and_never_store_secret(self):
        await self.login()
        draft = self.draft()
        _, provider = await self.mutate('POST', '/providers', draft)
        response = await self.client.get(PREFIX+'/provider-saves/'+draft['requestId'])
        self.assertEqual(response.status, 200)
        self.assertNotIn(draft['apiKey'], await response.text())
        with self.panel.state.db() as db:
            dump = '\n'.join(db.iterdump())
        self.assertNotIn(draft['apiKey'], dump)
        self.assertNotIn('requestId', provider)
        await self.mutate('POST', '/auth/logout', {})
        response = await self.client.get(PREFIX+'/provider-saves/'+draft['requestId'])
        self.assertEqual(response.status, 401)

    async def test_invalid_request_id_and_unknown_receipt(self):
        await self.login()
        for value in ('', 'short', ['not-a-string'], 'x'*161):
            response, _ = await self.mutate('POST', '/providers', {**self.draft(), 'requestId':value})
            self.assertEqual(response.status, 400)
        response = await self.client.get(PREFIX+'/provider-saves/provider-unknown-0001')
        self.assertEqual(response.status, 404)
        self.assertEqual((await response.json())['error']['code'], 'SAVE_UNKNOWN')
        self.assertEqual(len(self.panel.state.list('provider')), 1)

    async def test_receipt_and_entity_commit_or_rollback_together(self):
        await self.login()
        with self.panel.state.db() as db:
            db.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON save_receipts BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        response, _ = await self.mutate('POST', '/providers', self.draft())
        self.assertEqual(response.status, 409)
        self.assertEqual(len(self.panel.state.list('provider')), 1)
        with self.panel.state.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM save_receipts').fetchone()[0], 0)
            db.execute('DROP TRIGGER fail_receipt')
        response, _ = await self.mutate('POST', '/providers', self.draft())
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.panel.state.list('provider')), 2)

    async def test_concurrent_retries_share_atomic_receipt(self):
        receipt = ('provider-concurrent-0001', self.panel.state.save_identity('provider-concurrent-0001', self.draft()))
        def save(number):
            return self.panel.state.put('provider', 'attempt-'+str(number), {'label':'One save'},
                                        secret='test-secret', create=True, receipt=receipt)
        with ThreadPoolExecutor(max_workers=5) as executor:
            saved = list(executor.map(save, range(10)))
        self.assertTrue(all(item == saved[0] for item in saved))
        self.assertEqual(len(self.panel.state.list('provider')), 2)


if __name__ == '__main__':
    unittest.main()
