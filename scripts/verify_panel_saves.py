"""Run panel configuration regressions with disposable SQLite and local fake HTTP.

PANEL_TEST_ROOT may point at a staged/installed source snapshot. No production
database, model endpoint or QQ sender is used. Inherited tests run only once.
"""
import importlib
import os
import sys
import unittest
from pathlib import Path

root = Path(os.environ.get('PANEL_TEST_ROOT', Path(__file__).resolve().parents[1])).resolve()
sys.path[:0] = [str(root), str(root/'tests')]
suite = unittest.TestSuite()
for name in ('test_admin_panel', 'test_model_switching', 'test_task_timing_projection', 'test_provider_save_recovery', 'test_model_validation_recovery', 'test_profile_publication', 'test_profile_save_recovery', 'test_knowledge_search', 'test_knowledge_save_recovery', 'test_panel_desktop_monitoring'):
    module = importlib.import_module(name)
    for value in vars(module).values():
        if isinstance(value, type) and issubclass(value, unittest.TestCase) and value.__module__ == name:
            for method in vars(value):
                if method.startswith('test_'):
                    suite.addTest(value(method))
result = unittest.TextTestRunner(verbosity=1).run(suite)
raise SystemExit(0 if result.wasSuccessful() else 1)
