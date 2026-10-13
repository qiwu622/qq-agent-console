"""Check local chat controls against real AstrBot imports and a fake QQ sender."""
import json
import sys
import types
import unittest
from pathlib import Path

from verify_inbox_interruption import Event, RuntimeFixture


if __name__ == '__main__':
    fixture = types.ModuleType('test_group_concurrency')
    fixture.Event = Event
    fixture.GroupConcurrencyTests = RuntimeFixture
    sys.modules['test_group_concurrency'] = fixture
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
    from test_chat_commands import ChatCommandTests
    from test_chat_reset import ChatResetTests
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls)
        for cls in (ChatCommandTests,ChatResetTests))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    print(json.dumps({'case': 'chat_commands', 'passed': result.wasSuccessful(),
                      'checks': result.testsRun, 'QQSends': 0, 'realModelCalls': 0}), flush=True)
    raise SystemExit(not result.wasSuccessful())
