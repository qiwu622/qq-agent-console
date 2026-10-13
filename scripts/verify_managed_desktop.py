"""Real installed imports, isolated SQLite, simulated desktop and QQ only."""
import importlib
import json
import sys
import types
import unittest
from pathlib import Path

from verify_inbox_interruption import m, Event, RuntimeFixture


if __name__=='__main__':
    class ManagedRuntimeFixture(RuntimeFixture,unittest.IsolatedAsyncioTestCase):
        pass
    fixture=types.ModuleType('test_group_concurrency')
    fixture.Event=Event
    fixture.GroupConcurrencyTests=ManagedRuntimeFixture
    fixture.group_module=importlib.import_module('astrbot_plugin_codex_qq_bridge.group_inbox')
    sys.modules['test_group_concurrency']=fixture
    bridge=types.ModuleType('test_bridge')
    bridge.load_module=lambda name,filename:importlib.import_module(name)
    sys.modules['test_bridge']=bridge
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tests'))
    from test_desktop_watch_service import DesktopWatchTests
    from test_desktop_watch_lifecycle import DesktopWatchLifecycleTests
    from test_desktop_watch_concurrency import DesktopWatchConcurrencyTests
    from test_desktop_monitor_acceptance import MonitorAcceptanceTests
    from test_transport_health import TransportTests
    import test_timetable
    # Select the real installed/candidate module, not the test archive's copy.
    test_timetable.mod=importlib.import_module('astrbot_plugin_codex_qq_bridge.timetable')
    suite=unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(c)
        for c in (DesktopWatchTests,DesktopWatchLifecycleTests,MonitorAcceptanceTests,DesktopWatchConcurrencyTests,TransportTests,test_timetable.TimetableTests))
    result=unittest.TextTestRunner(verbosity=1).run(suite)
    print(json.dumps({'case':'managed_desktop','passed':result.wasSuccessful(),
        'checks':result.testsRun,'QQSends':0,'realModelCalls':0}),flush=True)
    raise SystemExit(not result.wasSuccessful())
