"""Real AstrBot send serialization with fake OneBot responses and isolated DB."""
import importlib
import json
import sys
import types
import unittest
from pathlib import Path

from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent
from verify_inbox_interruption import m, Event, RuntimeFixture
from verify_followup_boundaries import StateFixture


async def send_onebot(event, chain):
    await AiocqhttpMessageEvent.send_message(event.bot, chain, is_group=True, session_id=event.group)


if __name__ == '__main__':
    base = types.ModuleType('test_group_concurrency')
    base.Event = Event
    base.GroupConcurrencyTests = RuntimeFixture
    base.runtime_mod = importlib.import_module(m.CodexBridgeRuntime.__module__)
    base.send_onebot = send_onebot
    sys.modules['test_group_concurrency'] = base
    durable = types.ModuleType('test_conversation_state')
    durable.DurableStateTests = StateFixture
    sys.modules['test_conversation_state'] = durable
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
    from test_qq_receipt_confirmation import ReceiptFlowTests, ReceiptStorageTests
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls)
                               for cls in (ReceiptFlowTests, ReceiptStorageTests))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    print(json.dumps({'case': 'qq_receipt_confirmation', 'passed': result.wasSuccessful(),
                      'checks': result.testsRun, 'QQSends': 0, 'realModelCalls': 0}), flush=True)
    raise SystemExit(not result.wasSuccessful())
