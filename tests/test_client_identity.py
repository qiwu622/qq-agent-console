"""Known client introductions are optional metadata, not permission to rewrite data."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from infra.admin_panel.client_identity import instruction_text, strip_client_identity
from infra.admin_panel.provider_relay import create_app
from infra.admin_panel.state import PanelState

INTRO = 'You are a coding agent running in the Codex CLI, a terminal-based coding assistant.'


class IdentityTests(unittest.TestCase):
    def test_intro_removed_but_permissions_and_function_names_survive(self):
        text = INTRO + ' Codex CLI is an open source project led by OpenAI. Ask approval before deleting files.\nUse desktop_codex_list_threads.'
        clean = instruction_text(text)
        self.assertEqual(clean, 'Ask approval before deleting files.\nUse desktop_codex_list_threads.')
        self.assertEqual(instruction_text('You are Codex, based on GPT-5. Do not expose secrets.'), 'Do not expose secrets.')
        self.assertEqual(instruction_text('You are Codex, an AI agent based on GPT-5.2. Keep permission checks.'), 'Keep permission checks.')
        self.assertEqual(instruction_text("You are Claude Code, Anthropic's official CLI for Claude. Ask approval."), 'Ask approval.')
        # An unknown comma clause may contain policy, so do not remove it.
        policy = 'You are Codex, do not delete files without approval. Continue.'
        self.assertEqual(instruction_text(policy), policy)

    def test_quoted_code_and_user_supplied_examples_are_unchanged(self):
        for text in ['```text\n'+INTRO+'\n```', '> '+INTRO, '    '+INTRO,
                     'A user wrote: '+INTRO, 'Discuss Codex and DeepSeek Harness.']:
            self.assertEqual(instruction_text(text), text)

    def test_only_instruction_roles_are_projected_without_mutating_input(self):
        payload = {'instructions': INTRO, 'input': [
            {'role': 'developer', 'content': [{'type': 'input_text', 'text': INTRO+' Keep approval rules.'}]},
            {'role': 'user', 'content': INTRO}, {'role': 'assistant', 'content': INTRO},
            {'type': 'function_call', 'name': 'desktop_codex_list_threads', 'arguments': json.dumps({'text':INTRO})},
            {'type': 'function_call_output', 'call_id': 'call-1', 'output': INTRO},
            {'role': 'user', 'content': [{'type':'input_image','image_url':'data:image/png;base64,AAAA'}]},
        ], 'tools': [{'type':'function','name':'Codex','description':INTRO}], 'metadata':{'origin':'codex'}}
        before = copy.deepcopy(payload)
        result = strip_client_identity(payload)
        self.assertEqual(payload, before)
        self.assertNotIn(INTRO, result['instructions'])
        self.assertEqual(result['input'][0]['content'][0]['text'], 'Keep approval rules.')
        self.assertEqual(result['input'][1:], payload['input'][1:])
        self.assertEqual(result['tools'], payload['tools'])
        self.assertEqual(result['metadata'], payload['metadata'])
        self.assertEqual(strip_client_identity({'input': INTRO}), {'input': INTRO})


class RelayIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        self.captured = []
        async def receive(request):
            self.captured.append((await request.json(), request.headers.get('Authorization')))
            return web.json_response({'model':'actual-model','status':'completed','output':[]})
        app = web.Application(); app.router.add_post('/v1/responses', receive)
        self.upstream = TestServer(app); await self.upstream.start_server()
        self.cfg = {'stateDir':str(self.root/'panel'), 'bridgeDb':str(self.root/'bridge.db'),
                    'scopeTokens':{'admin':'a'*30,'public':'b'*30}, 'filterClientIdentity':True}
        state = PanelState(self.cfg['stateDir'], self.cfg['bridgeDb'])
        provider = state.put('provider','fixture',{'protocol':'openai_compatible',
            'baseUrl':str(self.upstream.make_url('/v1')), 'trustedLocalEndpoint':True},secret='upstream-secret')
        self.route = state.create_route('admin',provider,'actual-model','test-fingerprint')
        self.client = TestClient(TestServer(create_app(self.cfg))); await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close(); await self.upstream.close(); self.tmp.cleanup()

    async def test_actual_relay_filters_instructions_without_altering_credentials_or_user_data(self):
        payload = {'model':self.route,'instructions':INTRO+' Keep tool permissions.',
                   'input':[{'role':'user','content':INTRO}],'stream':False}
        response = await self.client.post('/v1/responses',headers={'Authorization':'Bearer '+'a'*30},json=payload)
        self.assertEqual(response.status, 200, await response.text())
        body, auth = self.captured[0]
        self.assertEqual(body['instructions'], 'Keep tool permissions.')
        self.assertEqual(body['input'], payload['input'])
        self.assertEqual(body['model'], 'actual-model')
        self.assertEqual(auth, 'Bearer upstream-secret')
        self.assertEqual((await response.json())['model'], self.route)

    async def test_filter_can_be_disabled_and_wrong_scope_never_reaches_upstream(self):
        self.cfg['filterClientIdentity'] = False
        payload = {'model':self.route,'instructions':INTRO,'input':'hello'}
        response = await self.client.post('/v1/responses',headers={'Authorization':'Bearer '+'a'*30},json=payload)
        self.assertEqual(response.status,200)
        self.assertEqual(self.captured[0][0]['instructions'],INTRO)
        response = await self.client.post('/v1/responses',headers={'Authorization':'Bearer '+'b'*30},json=payload)
        self.assertEqual(response.status,404)
        self.assertEqual(len(self.captured),1)


if __name__ == '__main__':unittest.main()
