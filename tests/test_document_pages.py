from test_attachment_archive import *
from astrbot_plugin_codex_qq_bridge.conversation_state import ConversationState


class DocumentPagesTests(unittest.IsolatedAsyncioTestCase):
    async def test_pages_require_full_coverage_and_remain_window_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=BridgeStore(str(Path(tmp)/'bridge.db'))
            store.ensure_chat('a','private','a');store.ensure_chat('b','private','b')
            p=Path(tmp)/'notes.txt';p.write_text('x'*34000+'TAIL',encoding='utf8')
            row=store.add_message(umo='a',message_id='m',sender_id='a',sender_name='a',sent_at=1,text='read',attachments=[{'kind':'path','path':str(p),'name':p.name}])
            state=ConversationState(store.path);task=state.admit(row)['task_id']
            aid=store.message_detail('a','m')['attachments'][0]['id']
            worker=ScopedContextServer(store,'127.0.0.1',0)
            app=web.Application();app.router.add_get('/v1/attachments/{attachment_id}',worker.attachment)
            async with TestClient(TestServer(app)) as client:
                path='/v1/attachments/'+aid+'?view=content&offset='
                headers={'Authorization':'Bearer '+store.issue_context_token('a')}
                self.assertEqual((await client.get(path+'0',headers={'Authorization':'Bearer '+store.issue_context_token('b')})).status,404)
                last=await (await client.get(path+'32000',headers=headers)).json()
                self.assertTrue(last['text'].endswith('TAIL'));self.assertFalse(last['completeRead'])
                self.assertEqual(state.missing_attachments(task),[aid])
                first=await (await client.get(path+'0',headers=headers)).json()
                self.assertTrue(first['hasMore']);self.assertFalse(first['completeRead'])
                middle=await (await client.get(path+str(first['nextOffset']),headers=headers)).json()
                self.assertTrue(middle['completeRead'])
                self.assertEqual(state.missing_attachments(task),[])
                p.write_bytes(b'\0binary')
                self.assertEqual((await client.get(path+'0',headers=headers)).status,422)

    async def test_scoped_documents_bypass_hapi_json_upload_limit(self):
        from test_transient_failure import CodexBridgeRuntime
        from unittest.mock import AsyncMock
        runtime=object.__new__(CodexBridgeRuntime)
        runtime._read_source=AsyncMock(side_effect=AssertionError('no Base64 upload for scoped files'))
        client=type('Client',(),{'post':AsyncMock()})()
        result=await runtime._upload_sources(client,'session',[{'_attachment_id':'scoped','name':'large.txt','size':100*1024*1024}])
        self.assertEqual(result,[]);client.post.assert_not_awaited()


if __name__=='__main__':unittest.main()
