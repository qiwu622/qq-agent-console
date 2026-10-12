"""Real HTTP/SQLite regressions; no QQ or model requests."""
import json
import time

from test_admin_panel import PanelTests, PREFIX


class KnowledgeSearchTests(PanelTests):
    def seed_notes(self, count=510):
        now = time.time()
        with self.panel.state.bridge(writable=True) as db:
            db.executemany('INSERT INTO knowledge_entries VALUES(?,?,?,?,?,?,?,?,?)', [
                (f'note-{i}', 'panel:global', f'Note {i}', 'fact', json.dumps({
                    'content': f'Body {i}', '_panel': {
                        'scope': 'global', 'kind': 'snippet', 'source': 'manual',
                        'tags': ['unique-old-tag'] if i == 0 else ['common'],
                    }}), 'test', 'admin', 1, now + i)
                for i in range(count)
            ])

    async def test_search_old_notes_before_limit_and_match_tags(self):
        await self.login()
        self.seed_notes()
        for query in ('Note 0', 'unique-old-tag', 'UNIQUE-OLD-TAG'):
            response = await self.client.get(PREFIX + '/knowledge', params={'query': query})
            data = await response.json()
            self.assertEqual(response.status, 200)
            self.assertEqual([item['id'] for item in data['items']], ['note-0'])
            self.assertEqual(data['total'], 1)
            self.assertFalse(data['hasMore'])

    async def test_counts_and_literal_filters_describe_matching_subset(self):
        await self.login()
        self.seed_notes()
        data = await (await self.client.get(PREFIX + '/knowledge')).json()
        self.assertEqual(len(data['items']), 500)
        self.assertEqual(data.get('total'), 510)
        self.assertEqual(data.get('limit'), 500)
        self.assertTrue(data.get('hasMore'))
        for params in ({'query': 'unique-old-tag', 'scope': 'group_specific'}, {'query': '%'}, {'query': '_'}, {'kind': 'instruction'}):
            data = await (await self.client.get(PREFIX + '/knowledge', params=params)).json()
            self.assertEqual(data['items'], [])
            self.assertEqual(data['total'], 0)
            self.assertFalse(data['hasMore'])

    async def test_saved_note_response_is_not_truncated_by_list_limit(self):
        await self.login()
        self.seed_notes()
        response, saved = await self.mutate('PUT', '/knowledge/note-0', {
            'expectedVersion': 1, 'title': 'Old edited note', 'content': 'Edited',
            'scope': 'global', 'kind': 'snippet', 'tags': [],
        })
        self.assertEqual(response.status, 200)
        self.assertEqual(saved['id'], 'note-0')
        self.assertEqual(saved['version'], 2)

    async def test_legacy_notes_remain_readable_and_queries_do_not_write(self):
        response = await self.client.get(PREFIX + '/knowledge')
        self.assertEqual(response.status, 401)
        await self.login()
        with self.panel.state.bridge(writable=True) as db:
            for item_id, value in [('plain', 'Legacy body'), ('tags', json.dumps({'content': 'Tagged body', '_panel': {'tags': None}}))]:
                db.execute('INSERT INTO knowledge_entries VALUES(?,?,?,?,?,?,?,?,?)', (item_id, 'qq:group:one', 'Legacy ' + item_id, 'fact', value, 'test', 'owner', 4, time.time()))
            before = [tuple(row) for row in db.execute('SELECT * FROM knowledge_entries ORDER BY id')]
        for query in ('plain', 'Tagged body'):
            data = await (await self.client.get(PREFIX + '/knowledge', params={'query': query})).json()
            self.assertEqual(data['total'], 1)
            self.assertEqual(data['items'][0]['tags'], [])
            self.assertEqual(data['items'][0]['scope'], 'group_specific')
        with self.panel.state.bridge() as db:
            self.assertEqual(before, [tuple(row) for row in db.execute('SELECT * FROM knowledge_entries ORDER BY id')])
        self.panel.connections.hapi.assert_not_called()
