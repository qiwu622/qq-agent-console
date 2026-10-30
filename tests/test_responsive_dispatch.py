"""Bounded independent-window execution and per-run terminal observations."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_bridge import runtime_mod


class ResponsiveDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_public_windows_progress_with_separate_admin_and_bounded_third(self):
        with patch.object(runtime_mod, 'AsyncHapiClient', lambda **kw: SimpleNamespace()):
            runtime = runtime_mod.CodexBridgeRuntime({},SimpleNamespace(path=None),None)
        entered={key:asyncio.Event() for key in ('one','two','three','admin')}
        release={key:asyncio.Event() for key in entered}
        observations={}
        async def run(**kw):
            key=kw['chat']['umo']
            await runtime._observe(terminalSeq=key)
            entered[key].set()
            await release[key].wait()
            observations[key]=runtime._observation.get()['terminalSeq']
            return runtime_mod.BridgeResult(text=key,terminal=True)
        runtime._run=run
        tasks=[]
        try:
            for key in entered:
                tasks.append(asyncio.create_task(runtime.run(chat={'umo':key},mode='server' if key=='admin' else 'normal')))
            await asyncio.wait_for(asyncio.gather(*(entered[key].wait() for key in ('one','two','admin'))),1)
            self.assertFalse(entered['three'].is_set())
            release['one'].set()
            await asyncio.wait_for(entered['three'].wait(),1)
            for event in release.values():event.set()
            await asyncio.gather(*tasks)
            self.assertEqual(observations,{key:key for key in entered})
        finally:
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)


if __name__=='__main__':unittest.main()
