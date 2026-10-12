"""Profile save acknowledgements survive loss without reapplying configuration."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_admin_panel as base
from infra.admin_panel.app import PREFIX
from infra.admin_panel.state import PanelState


class ProfileSaveRecoveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.PanelTests.asyncSetUp
    asyncTearDown = base.PanelTests.asyncTearDown
    login = base.PanelTests.login
    mutate = base.PanelTests.mutate

    async def test_lost_update_response_retry_returns_original_version(self):
        await self.login()
        draft = dict(expectedVersion=1, requestId='profile-save-0001')
        response, first = await self.mutate('PUT', '/profiles/admin', draft)
        self.assertEqual(response.status, 200)
        response, retry = await self.mutate('PUT', '/profiles/admin', draft)
        self.assertEqual(response.status, 200, retry)
        self.assertEqual(retry['version'], first['version'])
        self.assertEqual(len(self.panel.state.profile_history('admin')), 1)

    async def test_lost_restore_response_does_not_restore_twice(self):
        await self.login()
        await self.mutate('PUT', '/profiles/admin', dict(expectedVersion=1))
        draft = dict(expectedVersion=2, historyVersion=1, requestId='profile-restore-0001')
        _, first = await self.mutate('POST', '/profiles/admin/restore', draft)
        response, retry = await self.mutate('POST', '/profiles/admin/restore', draft)
        self.assertEqual(response.status, 200, retry)
        self.assertEqual(retry['version'], first['version'])
        self.assertEqual(retry['restoredFromVersion'], 1)
        self.assertEqual(len(self.panel.state.profile_history('admin')), 2)

    async def test_restart_and_later_edit_receipt_is_read_only_and_not_reapplied(self):
        await self.login()
        draft = dict(expectedVersion=1, requestId='profile-restart-0001')
        await self.mutate('PUT', '/profiles/admin', draft)
        await self.mutate('PUT', '/profiles/admin', dict(expectedVersion=2))
        self.panel.state = PanelState(self.root/'panel', self.db)
        current = self.panel.state.get('profile', 'admin')
        snapshot = (self.root/'admin-panel/runtime-profiles.json').read_bytes()
        with patch.object(self.panel, 'publish_profiles', side_effect=AssertionError('must not publish')):
            response = await self.client.get(PREFIX+'/profile-saves/'+draft['requestId'])
            self.assertEqual(response.status, 200)
            receipt = await response.json()
            self.assertEqual(receipt['version'], 2)
            self.assertEqual(receipt['currentProfileVersion'], 3)
            response, retry = await self.mutate('PUT', '/profiles/admin', draft)
            self.assertEqual(response.status, 200)
            self.assertEqual(retry['version'], 2)
        self.assertEqual(self.panel.state.get('profile', 'admin'), current)
        self.assertEqual((self.root/'admin-panel/runtime-profiles.json').read_bytes(), snapshot)

    async def test_request_identity_cannot_change_payload_target_or_operation(self):
        await self.login()
        draft = dict(expectedVersion=1, requestId='profile-identity-0001')
        await self.mutate('PUT', '/profiles/admin', draft)
        for method, url, changes in [('PUT','/profiles/admin',{'modelId':'changed'}),
                                     ('PUT','/profiles/public',{}),
                                     ('POST','/profiles/admin/restore',{'historyVersion':1})]:
            response, result = await self.mutate(method, url, {**draft, **changes})
            self.assertEqual(response.status, 409, result)
            self.assertEqual(result['error']['code'], 'IDEMPOTENCY_CONFLICT')
        self.assertEqual(self.panel.state.get('profile', 'admin')['version'], 2)

    async def test_concurrent_routed_retries_create_exactly_one_route(self):
        await self.login()
        self.panel.config['providerRelayEnabled'] = True
        self.panel.publish_profiles()
        profile = self.panel.state.get('profile','admin')
        arrived = 0
        gate = asyncio.Event()
        async def ready(scope):
            nonlocal arrived
            arrived += 1
            if arrived == 6:
                gate.set()
            await asyncio.wait_for(gate.wait(), 3)
        self.panel.relay_ready = ready
        with self.panel.state.db() as db:
            routes_before = db.execute('SELECT count(*) FROM provider_routes').fetchone()[0]
        draft = dict(expectedVersion=profile['version'], requestId='profile-concurrent-0001')
        results = await asyncio.gather(*(self.mutate('PUT','/profiles/admin',draft) for _ in range(6)))
        self.assertEqual([response.status for response, _ in results], [200]*6)
        self.assertEqual(len({result['runtimeModelId'] for _,result in results}), 1)
        with self.panel.state.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM provider_routes').fetchone()[0], routes_before+1)

    async def test_receipt_failure_rolls_back_route_profile_and_history(self):
        await self.login()
        self.panel.config['providerRelayEnabled'] = True
        self.panel.publish_profiles()
        self.panel.relay_ready = AsyncMock()
        before = self.panel.state.get('profile','admin')
        history = self.panel.state.profile_history('admin')
        with self.panel.state.db() as db:
            routes_before = db.execute('SELECT count(*) FROM provider_routes').fetchone()[0]
            db.execute("CREATE TRIGGER fail_profile_receipt BEFORE INSERT ON profile_save_receipts BEGIN SELECT RAISE(ABORT, 'injected'); END")
        response, _ = await self.mutate('PUT','/profiles/admin',dict(expectedVersion=before['version'],requestId='profile-atomic-0001'))
        self.assertNotEqual(response.status, 200)
        self.assertEqual(self.panel.state.get('profile','admin'), before)
        self.assertEqual(self.panel.state.profile_history('admin'), history)
        with self.panel.state.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM provider_routes').fetchone()[0], routes_before)
            self.assertEqual(db.execute('SELECT count(*) FROM profile_save_receipts').fetchone()[0], 0)

    async def test_commit_before_publication_failure_can_be_reconciled_without_side_effect(self):
        await self.login()
        self.panel.publish_profiles()
        draft = dict(expectedVersion=1, requestId='profile-before-publish-0001')
        with patch.object(self.panel, 'finish_profile_publication', side_effect=RuntimeError('injected')):
            response, _ = await self.mutate('PUT','/profiles/admin',draft)
        self.assertEqual(response.status, 500)
        self.assertEqual(self.panel.state.get('profile','admin')['version'], 2)
        with patch.object(self.panel, 'validate_profile', side_effect=AssertionError('no repeated validation')):
            response, result = await self.mutate('PUT','/profiles/admin',draft)
        self.assertEqual(response.status, 200)
        self.assertEqual(result['publicationStatus'], 'unpublished')
        self.assertEqual(result['version'], 2)
        response, result = await self.mutate('POST','/profiles/admin/publish',dict(expectedVersion=2))
        self.assertEqual(response.status, 200)
        self.assertEqual(result['publicationStatus'], 'published')

    async def test_receipt_auth_namespaces_invalid_id_and_legacy_client(self):
        response = await self.client.get(PREFIX+'/profile-saves/profile-auth-0001')
        self.assertEqual(response.status, 401)
        await self.login()
        response, _ = await self.mutate('PUT','/profiles/admin',dict(expectedVersion=1,requestId='profile-auth-0001'),csrf=False)
        self.assertEqual(response.status, 403)
        for request_id in ('', 'short', 123, 'x'*161):
            response, _ = await self.mutate('PUT','/profiles/admin',dict(expectedVersion=1,requestId=request_id))
            self.assertEqual(response.status, 400)
        await self.mutate('PUT','/profiles/admin',dict(expectedVersion=1,requestId='profile-auth-0001'))
        response = await self.client.get(PREFIX+'/provider-saves/profile-auth-0001')
        self.assertEqual(response.status, 404)
        response = await self.client.get(PREFIX+'/profile-saves/profile-missing-0001')
        self.assertEqual((await response.json())['error']['code'], 'SAVE_UNKNOWN')
        response, result = await self.mutate('PUT','/profiles/admin',dict(expectedVersion=2))
        self.assertEqual(response.status, 200)
        self.assertEqual(result['version'], 3)
        with self.panel.state.db() as db:
            receipt = db.execute('SELECT body FROM profile_save_receipts').fetchone()[0]
        self.assertNotIn('sk-test-private-credential', receipt)
        self.assertNotIn('requestId', json.loads(receipt))


if __name__ == '__main__':
    unittest.main()
