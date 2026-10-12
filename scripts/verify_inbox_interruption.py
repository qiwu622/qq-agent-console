"""Run interruption regressions with the installed AstrBot plugin and fake I/O.

No production database, model client, or QQ transport is opened. Place the
tests/ directory alongside scripts/ when staging this acceptance check.
"""
import asyncio
import contextvars
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

from verify_group_runtime import m, Event as BaseEvent


class Event(BaseEvent):
    def __init__(self, number, sender=None, group='123', text=None):
        super().__init__(number, group)
        self.message_obj.message_id = str(number)
        self.message_str = text or 'question-' + str(number)
        self.sender = sender or 'user-' + str(number)


class RuntimeFixture:
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='qq-interruption-')
        self.addCleanup(self.tmp.cleanup)
        p = self.plugin = object.__new__(m.CodexQQBridgePlugin)
        p.config = {'server_admin_qq': 'admin', 'group_live_inbox': True, 'private_live_inbox': True}
        p.store = m.BridgeStore(str(Path(self.tmp.name) / 'bridge.db'))
        p._turn_queue = m.TurnQueue(p.config)
        p._request_tasks = set()
        p._active_events, p._active_runs, p._pending_interactions = {}, {}, {}
        p._group_inboxes = {}
        p._ingest_lock = asyncio.Lock()
        p._public_gate = asyncio.Semaphore(1)
        p._current_umo = contextvars.ContextVar('umo', default='')
        p._current_sender = contextvars.ContextVar('sender', default='')
        p._load_persona = lambda: ''
        async def no_tools(*args):
            return []
        p.qq_tool_bridge = types.SimpleNamespace(list_tools=no_tools)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.calls, self.tasks = [], []
        async def run(**kwargs):
            self.calls.append(kwargs)
            self.entered.set()
            await self.release.wait()
            raise AssertionError('interruption fixture must not finish model work')
        def forbid_client(*args):
            raise AssertionError('acceptance must not create a network client')
        p.runtime = types.SimpleNamespace(run=run, client_for_mode=forbid_client)

    def submit(self, event):
        task = asyncio.create_task(self.plugin.bridge_all_messages(event))
        self.tasks.append(task)
        return task

    async def asyncTearDown(self):
        for task in self.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


if __name__ == '__main__':
    # Substitute only the test fixture; all routing/state methods are from the
    # actual imported plugin, without the AST-based local test loader.
    fixture = types.ModuleType('test_group_concurrency')
    fixture.Event = Event
    fixture.GroupConcurrencyTests = RuntimeFixture
    sys.modules['test_group_concurrency'] = fixture
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
    from test_inbox_interruption import InboxInterruptionTests
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(InboxInterruptionTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    print(json.dumps({'case': 'inbox_interruption', 'passed': result.wasSuccessful(),
                      'checks': result.testsRun, 'QQSends': 0, 'realModelCalls': 0}), flush=True)
    raise SystemExit(not result.wasSuccessful())
