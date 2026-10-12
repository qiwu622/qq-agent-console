"""Recover validation admission without making another upstream request."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import test_admin_panel as base
from infra.admin_panel.app import PREFIX
from infra.admin_panel.state import PanelState


class ModelValidationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.PanelTests.asyncSetUp
    asyncTearDown = base.PanelTests.asyncTearDown
    login = base.PanelTests.login
    mutate = base.PanelTests.mutate

    async def test_submitted_validation_is_readable_by_request_without_resubmission(self):
        await self.login()
        draft = dict(providerId='native', modelId='glm-5.3-flash', harnessId='codex',
                     reasoningEffort='max', requestId='validation-recovery-0001')
        runner = AsyncMock()
        with patch('infra.admin_panel.app.run_validation', runner):
            response, submitted = await self.mutate('POST', '/model-validations', draft)
            self.assertEqual(response.status, 202)
            await asyncio.gather(*list(self.panel.jobs))
            response = await self.client.get(PREFIX+'/model-validations/by-request/'+draft['requestId'])
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())['id'], submitted['id'])
            self.assertEqual(runner.await_count, 1)
            self.panel.state = PanelState(self.root/'panel', self.db)
            self.panel.state.recover()
            response = await self.client.get(PREFIX+'/model-validations/by-request/'+draft['requestId'])
            recovered = await response.json()
            self.assertEqual(response.status, 200)
            self.assertEqual(recovered['id'], submitted['id'])
            self.assertEqual(recovered['status'], 'interrupted')
            self.assertEqual(runner.await_count, 1)
        self.assertEqual(len(self.panel.state.list('model_validation')), 1)

    async def test_unknown_and_unauthenticated_reads_cannot_create_validation(self):
        url = PREFIX+'/model-validations/by-request/unknown-request-0001'
        response = await self.client.get(url)
        self.assertEqual(response.status, 401)
        await self.login()
        response = await self.client.get(url)
        self.assertEqual(response.status, 404)
        self.assertEqual((await response.json())['error']['code'], 'VALIDATION_UNKNOWN')
        self.assertEqual(self.panel.state.list('model_validation'), [])

    async def test_ambiguous_legacy_request_is_not_guessed(self):
        await self.login()
        for number in range(2):
            self.panel.state.put('model_validation', str(number),
                                 dict(requestId='duplicate-old-request', status='failed'), create=True)
        response = await self.client.get(PREFIX+'/model-validations/by-request/duplicate-old-request')
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())['error']['code'], 'VALIDATION_AMBIGUOUS')
        self.assertEqual(len(self.panel.state.list('model_validation')), 2)


if __name__ == '__main__':
    unittest.main()
