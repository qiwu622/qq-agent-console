"""Database saves and runtime publication are distinct, observable outcomes."""
import json
import unittest
from unittest.mock import patch

import test_admin_panel as base
from infra.admin_panel.app import PREFIX, Panel


class ProfilePublicationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.PanelTests.asyncSetUp
    asyncTearDown = base.PanelTests.asyncTearDown
    login = base.PanelTests.login
    mutate = base.PanelTests.mutate

    def snapshot(self):
        return self.root/'admin-panel/runtime-profiles.json'

    async def failed_save(self):
        await self.login()
        self.panel.publish_profiles()
        before = self.snapshot().read_bytes()
        with patch('infra.admin_panel.app.os.replace', side_effect=PermissionError('injected')):
            response, result = await self.mutate('PUT', '/profiles/admin', dict(expectedVersion=1))
        self.assertEqual(self.panel.state.get('profile', 'admin')['version'], 2)
        self.assertEqual(self.snapshot().read_bytes(), before)
        self.assertEqual(response.status, 200, result)
        self.assertEqual(result['publicationStatus'], 'unpublished')
        self.assertEqual(result['applicationStatus'], 'failed')
        return result

    async def test_failed_publication_is_saved_but_never_ready(self):
        await self.failed_save()
        response = await self.client.get(PREFIX+'/profiles')
        profile = (await response.json())['items'][0]
        self.assertEqual(profile['version'], 2)
        self.assertEqual(profile['applicationStatus'], 'failed')
        self.assertEqual(profile['publicationStatus'], 'unpublished')
        self.assertEqual(profile['publishedVersion'], 1)

    async def test_retry_publishes_current_version_without_save_or_probe(self):
        await self.failed_save()
        history = self.panel.state.profile_history('admin')
        with patch.object(self.panel, 'validate_profile', side_effect=AssertionError('must not probe')):
            for _ in range(2):
                response, result = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=2))
                self.assertEqual(response.status, 200, result)
                self.assertEqual(result['version'], 2)
                self.assertEqual(result['publicationStatus'], 'published')
                self.assertEqual(result['applicationStatus'], 'future_only')
        self.assertEqual(self.panel.state.profile_history('admin'), history)
        self.assertEqual(json.loads(self.snapshot().read_text())['profiles']['admin']['version'], 2)

    async def test_stale_retry_and_auth_fail_without_publication(self):
        await self.login()
        self.panel.publish_profiles()
        before = self.snapshot().read_bytes()
        with patch.object(self.panel, 'publish_profiles', side_effect=AssertionError('must not publish')):
            response, _ = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=99))
            self.assertEqual(response.status, 409)
            response, _ = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=1), csrf=False)
            self.assertEqual(response.status, 403)
            await self.mutate('POST', '/auth/logout', {})
            response, _ = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=1))
            self.assertEqual(response.status, 401)
        self.assertEqual(self.snapshot().read_bytes(), before)

    async def test_corrupt_missing_or_mismatched_snapshot_cannot_claim_ready(self):
        await self.login()
        self.panel.publish_profiles()
        original = json.loads(self.snapshot().read_text())
        for content in ('invalid json', 'null', '[]', json.dumps({**original, 'profiles':[]})):
            with self.subTest(content=content):
                self.snapshot().write_text(content)
                response = await self.client.get(PREFIX+'/profiles')
                self.assertEqual(response.status, 200)
                profile = (await response.json())['items'][0]
                self.assertEqual(profile['publicationStatus'], 'unpublished')
                self.assertEqual(profile['applicationStatus'], 'failed')
        original['profiles']['admin']['modelId'] = 'wrong-model'
        self.snapshot().write_text(json.dumps(original))
        response = await self.client.get(PREFIX+'/profiles')
        self.assertEqual((await response.json())['items'][0]['applicationStatus'], 'failed')
        self.snapshot().unlink()
        response = await self.client.get(PREFIX+'/profiles')
        self.assertEqual((await response.json())['items'][0]['publicationStatus'], 'unpublished')

    async def test_old_ack_does_not_hide_unpublished_config(self):
        await self.login()
        self.panel.publish_profiles()
        profile = self.panel.state.get('profile', 'admin')
        (self.root/'admin-panel/applied-admin.json').write_text(json.dumps(dict(
            profileVersion=profile['version'], modelId=profile['modelId'], harnessId=profile['harnessId'])))
        self.snapshot().unlink()
        response = await self.client.get(PREFIX+'/profiles')
        result = (await response.json())['items'][0]
        self.assertEqual(result['effectiveSessionProfileVersion'], 1)
        self.assertEqual(result['applicationStatus'], 'failed')

    async def test_history_restore_reports_partial_commit_and_retry_preserves_version(self):
        await self.login()
        await self.mutate('PUT', '/profiles/admin', dict(expectedVersion=1))
        with patch('infra.admin_panel.app.os.replace', side_effect=OSError('injected')):
            response, result = await self.mutate('POST', '/profiles/admin/restore', dict(expectedVersion=2, historyVersion=1))
        self.assertEqual(response.status, 200, result)
        self.assertEqual(result['version'], 3)
        self.assertEqual(result['publicationStatus'], 'unpublished')
        response, result = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=3))
        self.assertEqual(response.status, 200)
        self.assertEqual(result['version'], 3)
        self.assertEqual(result['restoredFromVersion'], 1)

    async def test_restart_with_unwritable_handoff_can_report_pending_publication(self):
        await self.failed_save()
        with patch('infra.admin_panel.app.os.replace', side_effect=PermissionError('injected')):
            restarted = Panel(self.config)
        self.assertEqual(restarted.observed_profiles()[0]['publicationStatus'], 'unpublished')
        self.assertEqual(restarted.state.get('profile', 'admin')['version'], 2)

    async def test_failed_retry_stays_unpublished_and_disabled_runtime_is_explicit(self):
        await self.failed_save()
        with patch('infra.admin_panel.app.os.replace', side_effect=PermissionError('injected')):
            response, result = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=2))
        self.assertEqual(response.status, 200)
        self.assertEqual(result['publicationStatus'], 'unpublished')
        self.assertEqual(result['version'], 2)
        self.panel.config['runtimeEnabled'] = False
        response, result = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=2))
        self.assertEqual(result['publicationStatus'], 'disabled')
        self.assertEqual(result['version'], 2)
        self.assertEqual(result['applicationStatus'], 'pending')

    async def test_republish_keeps_other_scopes_latest_config_and_existing_route(self):
        await self.login()
        self.panel.config['providerRelayEnabled'] = True
        self.panel.publish_profiles()
        admin = self.panel.state.get('profile', 'admin')
        public = self.panel.state.put('profile', 'public', {**admin, 'scope':'public', 'modelId':'public-new'}, create=True)
        with patch.object(self.panel.state, 'create_route', side_effect=AssertionError('must not create routes')):
            response, result = await self.mutate('POST', '/profiles/admin/publish', dict(expectedVersion=admin['version']))
        self.assertEqual(response.status, 200)
        snapshot = json.loads(self.snapshot().read_text())['profiles']
        self.assertEqual(snapshot['public'], public)
        self.assertEqual(result['runtimeModelId'], admin['runtimeModelId'])
        self.assertEqual(result['version'], admin['version'])


if __name__ == '__main__':
    unittest.main()
