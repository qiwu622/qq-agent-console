"""Behavioral guard: an apparent terminal reply cannot erase unfulfilled QQ work."""
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock,Mock,patch

name='astrbot_plugin_codex_qq_bridge'
package=types.ModuleType(name);package.__path__=[str(Path(__file__).resolve().parents[1]/'plugin'/name)]
sys.modules[name]=package
bridge=types.ModuleType(name+'.bridge_runtime')
bridge.CodexTurnError=type('CodexTurnError',(RuntimeError,),{})
sys.modules[bridge.__name__]=bridge
native=importlib.import_module(name+'.native_runtime')


class NativeRouting(unittest.IsolatedAsyncioTestCase):
    async def test_fake_tool_text_gets_one_readonly_correction(self):
        runtime=types.SimpleNamespace(store=types.SimpleNamespace(audit=Mock()))
        inbox=types.SimpleNamespace(pending=lambda:[dict(seen=True,proposed_final=False)])
        chat=dict(umo='group',_group_inbox=inbox,_user_goal='solve a problem')
        good=types.SimpleNamespace(text='[[QQ_MESSAGE:1]]42[[/QQ_MESSAGE]]')
        with patch.object(native,'_run_once',new=AsyncMock(side_effect=[types.SimpleNamespace(text='mcp__qq_context__request fake JSON'),good])) as run:
            self.assertIs(await native.run_native(runtime,chat=chat,mode='normal',prompt='task',upload_sources=[]),good)
            self.assertEqual(run.await_count,2)
            self.assertFalse(run.await_args_list[0].kwargs['correction'])
            self.assertTrue(run.await_args_list[1].kwargs['correction'])

    async def test_repeated_empty_completion_is_failure(self):
        runtime=types.SimpleNamespace(store=types.SimpleNamespace(audit=Mock()))
        chat=dict(umo='group',_group_inbox=types.SimpleNamespace(pending=lambda:[dict(seen=True)]))
        with patch.object(native,'_run_once',new=AsyncMock(return_value=types.SimpleNamespace(text='GROUP_DONE'))) as run:
            with self.assertRaises(bridge.CodexTurnError):
                await native.run_native(runtime,chat=chat,mode='normal',prompt='task',upload_sources=[])
            self.assertEqual(run.await_count,2)

    async def test_unread_late_messages_stay_for_next_round(self):
        runtime=types.SimpleNamespace(store=types.SimpleNamespace(audit=Mock()))
        chat=dict(umo='group',_group_inbox=types.SimpleNamespace(pending=lambda:[dict(seen=False)]))
        with patch.object(native,'_run_once',new=AsyncMock(return_value=types.SimpleNamespace(text='GROUP_DONE'))) as run:
            await native.run_native(runtime,chat=chat,mode='normal',prompt='task',upload_sources=[])
            self.assertEqual(run.await_count,1)


if __name__=='__main__':unittest.main()
