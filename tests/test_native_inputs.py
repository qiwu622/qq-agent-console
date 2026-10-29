"""Native live input persistence, authentication and ambiguous-write boundaries."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from test_native_harness import NativeBrokerTests
from infra.native_harness.live_inputs import LiveInputs


class NativeInputTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=NativeBrokerTests.asyncSetUp
    asyncTearDown=NativeBrokerTests.asyncTearDown
    submit=NativeBrokerTests.submit

    async def insert(self,local='one',text='supplement',token='context-token'):
        return await self.client.post('/v1/runs/'+'a'*32+'/inputs',headers=self.headers,
            json=dict(localId=local,text=text,contextToken=token))

    async def test_scope_expiry_and_terminal_are_rejected_without_dispatch(self):
        await self.submit()
        self.assertEqual((await self.insert(token='expired')).status,403)
        self.assertEqual((await self.insert(local='../invalid')).status,400)
        self.broker.save('a'*32,'completed',{'text':'done','terminal':True})
        self.pending.set()
        self.assertEqual((await (await self.insert()).json())['status'],'cancelled')

    async def test_duplicate_and_conflict_never_write_twice(self):
        await self.submit()
        writes=[]
        async def drain():pass
        await self.broker.inputs.attach('a'*32,SimpleNamespace(write=writes.append,drain=drain,close=lambda:None))
        for _ in range(2):self.assertEqual((await (await self.insert()).json())['status'],'dispatched')
        self.assertEqual(len(writes),1)
        self.assertEqual((await self.insert(text='different')).status,409)
        self.assertEqual(self.broker.inputs.cancel('a'*32,'one'),'indeterminate')
        self.broker.inputs.observe('a'*32,dict(type='qq_input',localId='one',status='invoked'))
        self.assertEqual(self.broker.inputs.cancel('a'*32,'one'),'invoked')
        self.assertEqual(json.loads(writes[0])['runId'],'a'*32)

    async def test_cancel_queued_input_and_end_race_do_not_replay(self):
        await self.submit();await self.insert()
        self.assertEqual(self.broker.inputs.cancel('a'*32,'one'),'cancelled')
        writes=[]
        async def drain():pass
        await self.broker.inputs.attach('a'*32,SimpleNamespace(write=writes.append,drain=drain,close=lambda:None))
        self.assertFalse(writes)
        self.broker.inputs.seal('a'*32)
        self.assertEqual((await (await self.insert(local='late')).json())['status'],'cancelled')
        self.assertFalse(writes)

    async def test_lost_pipe_result_stays_uncertain_without_retry(self):
        await self.submit();writes=[]
        async def drain():raise BrokenPipeError()
        await self.broker.inputs.attach('a'*32,SimpleNamespace(write=writes.append,drain=drain,close=lambda:None))
        for _ in range(2):self.assertEqual((await (await self.insert()).json())['status'],'indeterminate')
        self.assertEqual(len(writes),1)
        self.broker.inputs.finish('a'*32,False)
        self.assertEqual(self.broker.inputs.get('a'*32,'one'),'indeterminate')

    async def test_restart_retains_consumption_but_never_replays_uncertain_input(self):
        await self.submit()
        for local in ('queued','sent','read'):await self.insert(local=local)
        self.broker.inputs.set('a'*32,'sent','dispatched')
        self.broker.inputs.set('a'*32,'read','invoked')
        recovered=LiveInputs(self.broker.db)
        self.assertEqual([recovered.get('a'*32,key) for key in ('queued','sent','read')],
                         ['cancelled','indeterminate','invoked'])
        self.assertFalse(recovered.queues)


if __name__=='__main__':unittest.main()
