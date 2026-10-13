"""Exercise the real installed follow-up state/ingress with isolated SQLite/I/O."""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

from verify_inbox_interruption import m, Event, RuntimeFixture


class StateFixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='qq-watch-state-')
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.db'
        self.store = m.BridgeStore(str(self.path))
        self.now = [1000.0]
        self.state = m.ConversationState(self.path, lambda: self.now[0])
        self.store.ensure_chat('g', 'group', 'g')

    def message(self, mid, sender='u', text='请查看图片'):
        return self.store.add_message(umo='g', message_id=mid, sender_id=sender,
            sender_name=sender, sent_at=int(self.now[0]), text=text, attachments=[])


if __name__ == '__main__':
    base = types.ModuleType('test_group_concurrency')
    base.Event = Event
    base.Reply = lambda mid: m.Comp.Reply(id=mid)
    base.GroupConcurrencyTests = RuntimeFixture
    sys.modules['test_group_concurrency'] = base
    durable = types.ModuleType('test_conversation_state')
    durable.DurableStateTests = StateFixture
    sys.modules['test_conversation_state'] = durable
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
    from test_followup_boundaries import WatchStateTests, WatchIngressTests
    from test_continuation_routing import ContinuationStateTests, ContinuationIngressTests
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls)
                               for cls in (WatchStateTests, WatchIngressTests,
                                           ContinuationStateTests, ContinuationIngressTests))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    print(json.dumps({'case': 'followup_boundaries', 'passed': result.wasSuccessful(),
                      'checks': result.testsRun, 'QQSends': 0, 'realModelCalls': 0}), flush=True)
    raise SystemExit(not result.wasSuccessful())
