import asyncio
import json
import tempfile
import unittest
from contextvars import ContextVar
from pathlib import Path

from test_bridge import CodexBridgeRuntime, runtime_mod


class RuntimeProfiles(unittest.IsolatedAsyncioTestCase):
    async def test_lanes_keep_immutable_model_snapshots(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); directory=root/'admin-panel';directory.mkdir()
            path=directory/'runtime-profiles.json'
            document=dict(nativeProviderId='native',profiles={scope:dict(harnessId='codex',providerId='native',modelId=model,reasoningEffort='max',version=1) for scope,model in [('admin','admin-model'),('public','public-model')]})
            path.write_text(json.dumps(document))
            runtime=CodexBridgeRuntime.__new__(CodexBridgeRuntime)
            runtime.config=dict(model='original',reasoning_effort='high')
            runtime.store=type('Store',(),dict(path=root/'bridge.db'))()
            runtime._panel_profile=ContextVar('test-profile',default={})
            runtime._request_gates=dict(normal=asyncio.Semaphore(1),admin=asyncio.Semaphore(1))
            both=asyncio.Event();resume=asyncio.Event();seen=[]
            async def run(**kwargs):
                first=runtime._runtime_setting('model','')
                seen.append(first)
                if len(seen)==2:both.set()
                await resume.wait()
                return first,runtime._runtime_setting('model','')
            runtime._run=run
            tasks=[asyncio.create_task(runtime.run(chat={'umo':mode},mode=mode)) for mode in ('server','normal')]
            await asyncio.wait_for(both.wait(),2)
            document['profiles']['admin']['modelId']='changed-during-run'
            path.write_text(json.dumps(document))
            resume.set()
            self.assertEqual(await asyncio.gather(*tasks),[('admin-model','admin-model'),('public-model','public-model')])
            self.assertEqual(runtime._runtime_setting('model',''),'original')
            self.assertEqual(await runtime.run(chat={'umo':'server'},mode='server'),('changed-during-run','changed-during-run'))
            self.assertEqual(await runtime.run(chat={'umo':'pc'},mode='pc_admin'),('original','original'))

    async def test_unavailable_adapter_is_not_silently_substituted(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'admin-panel').mkdir()
            (root/'admin-panel/runtime-profiles.json').write_text(json.dumps(dict(nativeProviderId='native',profiles=dict(admin=dict(harnessId='claude-code',providerId='native',modelId='model')))))
            with self.assertRaises(RuntimeError):runtime_mod.read_profile(root/'bridge.db','server')


if __name__=='__main__':unittest.main()
