"""Prompt projection must preserve requests without leaking attachment transport data."""
import json
import tempfile
import types
import unittest
from pathlib import Path

import test_group_concurrency as base


class PromptHygieneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = object.__new__(base.Plugin)
        self.p.config = {'conversation_memory_enabled': False}
        self.p.store = base.BridgeStore(str(Path(self.tmp.name)/'bridge.db'))
        self.p._load_persona = lambda: ''
        self.chat = self.p.store.ensure_chat('qq:FriendMessage:admin', 'private', 'admin')
        self.source = {'componentType': 'file', 'name': 'report.txt', 'mimeType': 'text/plain',
                       'url': 'https://files.invalid/download?token=ATTACHMENT_SECRET',
                       'path': '/private/cache/report.txt', 'headers': {'Authorization': 'HEADER_SECRET'}}
        self.add('old', '之前的限制：只检查，不要修改服务器。', [self.source])
        self.text = '请解释 Codex 和 DSH 的差别，保留 https://example.test/path?a=1 的写法。'
        self.row = self.add('current', self.text, [self.source])
        self.chat['_message_row_id'] = self.row

    def add(self, mid, text, attachments=()):
        return self.p.store.add_message(umo=self.chat['umo'], message_id=mid, sender_id='admin',
            sender_name='user', sent_at=1, text=text, attachments=list(attachments))

    def build(self):
        return self.p._build_prompt(self.chat, 'admin', self.text, 'SCOPED_TOKEN', 'server')

    def test_current_request_not_duplicated_in_legacy_history_with_or_without_memory(self):
        for memory in (False, True):
            with self.subTest(memory=memory):
                self.p.config['conversation_memory_enabled'] = memory
                prompt = self.build()
                self.assertEqual(prompt.count(self.text), 1)
                self.assertIn('只检查，不要修改服务器', prompt)

    def test_attachment_projection_keeps_ids_and_names_but_not_transport_credentials(self):
        prompt = self.build()
        self.assertIn('report.txt', prompt)
        for source in self.p.store.recent_messages(self.chat['umo']):
            for attachment in source['attachments']:
                self.assertIn(attachment['id'], prompt)
        for secret in ('ATTACHMENT_SECRET', 'HEADER_SECRET', '/private/cache/', 'source_json'):
            self.assertNotIn(secret, prompt)
        self.assertIn(self.text, prompt)  # User URLs and product names are not regex-filtered.

    def test_live_snapshot_is_not_repeated_when_memory_is_disabled(self):
        state = self.p._conversation_state()
        inbox = base.group_module.GroupInbox(state, self.chat['umo'])
        event = types.SimpleNamespace(message_obj=types.SimpleNamespace(message_id='current'),
                                      get_sender_id=lambda:'admin', get_sender_name=lambda:'user')
        inbox.add(event, self.row, self.text, [])
        self.chat['_group_inbox'] = inbox
        snapshot = json.dumps(inbox.snapshot(), ensure_ascii=False)
        prompt = self.p._build_prompt(self.chat, 'admin', snapshot, 'SCOPED_TOKEN', 'server')
        self.assertEqual(prompt.count(self.text), 1)
        self.assertIn('goal_message_id', prompt)
        self.assertIn('covered_message_ids', prompt)
        self.assertNotIn('ATTACHMENT_SECRET', prompt)

    def test_one_native_tool_entry_preserves_scope_and_approval_rules(self):
        prompt = self.build()
        self.assertEqual(prompt.count('SCOPED_TOKEN'), 1)
        self.assertNotIn('qq-context --endpoint', prompt)
        self.assertNotIn('约10分钟', prompt)
        self.assertIn('mcp__qq_context__request', prompt)
        self.assertIn('不得绕过审批', prompt)
        self.assertIn('不能主动联系其他群或用户', prompt)
        self.assertIn('[[QQ_REPLY]]', prompt)


if __name__ == '__main__':
    unittest.main()
