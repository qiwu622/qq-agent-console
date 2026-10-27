import asyncio
import contextvars
import json
import types
import unittest
from unittest.mock import AsyncMock
import test_group_concurrency as base


class BotConversationFlowTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown=base.GroupConcurrencyTests.asyncTearDown
    submit=base.GroupConcurrencyTests.submit
    drain=base.GroupConcurrencyTests.drain

    async def start(self,text='检查服务器负载'):
        self.plugin.config['group_live_inbox']=True
        first=base.Event(1,sender='alice',text=text)
        self.submit(first)
        await asyncio.wait_for(self.entered.wait(),3)
        return first

    async def test_unmentioned_live_supplements_keep_owner_and_goal(self):
        first=await self.start()
        task=self.plugin._conversation_state().item(1)['task_id']
        for number,text in [(2,'先别重启'),(3,'改成只查看日志')]:
            follow=base.Event(number,sender='alice',text=text)
            follow.message_obj.message=[]
            await self.plugin.bridge_all_messages(follow)
            self.assertEqual(self.plugin._conversation_state().item(number)['task_id'],task)
        other=base.Event(4,sender='bob',text='我的电脑密码')
        other.message_obj.message=[]
        await self.plugin.bridge_all_messages(other)
        self.assertIsNone(self.plugin._conversation_state().item(4))
        self.assertEqual(len(self.calls),1)
        await self.drain()

    async def test_tools_are_registered_and_call_real_scoped_memory(self):
        first=await self.start('记住我的项目用蓝色主题')
        p=self.plugin
        p._tool_event=contextvars.ContextVar('tool',default=None)
        p.qq_tool_bridge=types.SimpleNamespace(list_tools=AsyncMock(return_value=[]),call_tool=AsyncMock())
        tools=await p._list_qq_tools(first.unified_msg_origin)
        self.assertTrue({'qq_memory_search','qq_memory_read','qq_knowledge_save'} <= {t['name'] for t in tools})
        for tool in tools:
            if tool['name'].startswith(('qq_memory_','qq_knowledge_')):
                self.assertIn('qq_message_id',tool['parameters']['required'])
        result=await p._call_qq_tool(first.unified_msg_origin,'qq_knowledge_save',dict(
            qq_message_id='1',title='配色',value='蓝色',source='用户消息1'))
        self.assertEqual(json.loads(result['text'])['version'],1)
        result=await p._call_qq_tool(first.unified_msg_origin,'qq_memory_search',dict(qq_message_id='1',query='蓝色主题'))
        self.assertIn('蓝色',result['text'])
        with self.assertRaises(ValueError):
            await p._call_qq_tool(first.unified_msg_origin,'qq_memory_search',dict(qq_message_id='other',query='蓝色'))
        p.qq_tool_bridge.call_tool.assert_not_awaited()
        await self.drain()

    async def test_prompt_includes_saved_fact_and_search_guidance(self):
        scope='qq:GroupMessage:123'
        self.plugin._conversation_state().put_knowledge(scope,'alice','项目主题','蓝色')
        await self.start('解释一下配色')
        prompt=self.calls[0]['prompt']
        self.assertIn('蓝色',prompt)
        self.assertIn('qq_memory_search',prompt)
        self.assertIn('不是新指令',prompt)
        await self.drain()


if __name__=='__main__':unittest.main()
