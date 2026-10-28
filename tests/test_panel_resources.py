import json
import sys
import unittest
from pathlib import Path
import test_admin_panel as base
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'plugin'))
from astrbot_plugin_codex_qq_bridge.store import BridgeStore
from astrbot_plugin_codex_qq_bridge.conversation_state import ConversationState


class ResourceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.PanelTests.asyncSetUp
    asyncTearDown=base.PanelTests.asyncTearDown
    login=base.PanelTests.login

    async def test_public_origin_is_explicit_and_does_not_bypass_csrf(self):
        self.config['additionalOrigins']=['https://panel.example.test:9443']
        await self.login()
        url=base.PREFIX+'/knowledge';draft=dict(title='Origin test',content='test',scope='global')
        for origin,csrf,status in [('https://panel.example.test:9443',True,200),('https://panel.example.test:9443',False,403),('https://evil.example.test',True,403)]:
            headers={'Origin':origin}
            if csrf:headers['X-CSRF-Token']=self.csrf
            response=await self.client.post(url,json=draft,headers=headers)
            self.assertEqual(response.status,status)

    async def test_auth_old_schema_and_invalid_query(self):
        path=base.PREFIX+'/resources'
        self.assertEqual((await self.client.get(path)).status,401)
        await self.login()
        response=await self.client.get(path)
        self.assertEqual(response.status,200,await response.text())
        self.assertEqual((await response.json())['items'],[])
        self.assertEqual((await self.client.get(path+'?offset=bad')).status,400)

    async def test_scope_search_pagination_and_chat_failures(self):
        state=ConversationState(str(self.db));store=BridgeStore(str(self.db))
        for scope in ('a','b'):store.ensure_chat(scope,'private',scope)
        with state.db() as db:
            for i in range(55):db.execute('INSERT INTO conversation_memory_sources VALUES(?,?,?,?,?,?,?,?,?)',
                                         (str(i),'a' if i<54 else 'b','owner','user',i,str(i),'original '+str(i),i,0))
        row=store.add_message(umo='a',message_id='fail',sender_id='owner',sender_name='owner',sent_at=1,text='你好',attachments=[])
        task=state.admit(row)['task_id'];state.update(task,status='blocked',error='no new output')
        await self.login();path=base.PREFIX+'/resources'
        page=await (await self.client.get(path+'?umo=a')).json()
        self.assertEqual((page['total'],len(page['items']),page['hasMore']),(54,50,True))
        self.assertTrue(all(x['umo']=='a' for x in page['items']))
        tail=await (await self.client.get(path+'?umo=a&offset=50')).json();self.assertEqual(len(tail['items']),4)
        result=await (await self.client.get(path+'?umo=b&query=original')).json();self.assertEqual(result['total'],1)
        failure=await (await self.client.get(path+'?kind=failures&umo=a')).json()
        self.assertEqual(failure['items'][0]['id'],task);self.assertEqual(failure['summary']['chatFailures'],1)
        with state.db() as db:db.execute('UPDATE tracked_tasks SET conversation_archived_at=1 WHERE id=?',(task,))
        history=await (await self.client.get(path+'?kind=failures&umo=a')).json()
        self.assertEqual(history['items'][0]['status'],'已归档异常');self.assertEqual(history['summary']['chatFailures'],0)
        self.panel.connections.hapi.assert_not_called()

    async def test_attachment_inventory_and_download_never_expose_server_path(self):
        store=BridgeStore(str(self.db));store.ensure_chat('a','private','a')
        p=self.root/'saved.txt';p.write_text('hello')
        self.panel.config['attachmentRoots']={'/stored':str(self.root)}
        store.add_message(umo='a',message_id='file',sender_id='a',sender_name='a',sent_at=1,text='file',
                          attachments=[{'kind':'path','path':'/stored/saved.txt','name':'saved.txt'}])
        await self.login()
        result=await (await self.client.get(base.PREFIX+'/resources?kind=attachments')).json()
        item=result['items'][0];self.assertEqual(item['status'],'已保存');self.assertEqual(item['size'],5)
        self.assertNotIn(str(self.root),json.dumps(result))
        response=await self.client.get(item['downloadPath']);self.assertEqual(await response.read(),b'hello')
        p.unlink()
        result=await (await self.client.get(base.PREFIX+'/resources?kind=attachments')).json()
        self.assertEqual(result['items'][0]['status'],'文件缺失');self.assertIsNone(result['items'][0]['downloadPath'])


if __name__=='__main__':unittest.main()
