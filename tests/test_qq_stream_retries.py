"""Config transaction regressions; all credentials and paths are synthetic."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / 'deploy/codex-account-proxy/disable_qq_stream_retries.py'
sys.path.insert(0, str(SOURCE.parent))
spec = importlib.util.spec_from_file_location('qq_stream_retries', SOURCE)
retry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retry)
sys.path.pop(0)


CONFIG = b'''model = "runtime-alias"
model_provider = "qq_opencode"
model_reasoning_effort = "high"
service_tier = "fast"
[features]
fast_mode = true
[model_providers.qq_opencode]
name = "QQ relay"
wire_api = "responses"
base_url = "http://127.0.0.1:6196/v1"
experimental_bearer_token = "synthetic-test-only"
request_max_retries = 3
[model_providers.unused]
name = "other"
wire_api = "responses"
stream_max_retries = 9
[projects."/workspace"]
trust_level = "trusted"
'''


class TransformTests(unittest.TestCase):
    def test_only_selected_provider_stream_retry_changes(self):
        expected = copy.deepcopy(tomllib.loads(CONFIG.decode()))
        expected['model_providers']['qq_opencode']['stream_max_retries'] = 0
        result = retry.transformed(CONFIG)
        self.assertEqual(tomllib.loads(result.decode()), expected)
        self.assertIn(b'experimental_bearer_token = "synthetic-test-only"', result)
        self.assertEqual(retry.transformed(result), result)

    def test_selected_quoted_provider_and_key(self):
        source = b'''model_provider = "qq.alias"
[ model_providers . 'qq.alias' ] # preserve table spelling
wire_api = "responses"
"stream_max_retries" = 6
'''
        result = retry.transformed(source)
        self.assertEqual(tomllib.loads(result.decode())['model_providers']['qq.alias']['stream_max_retries'], 0)
        self.assertIn(b"[ model_providers . 'qq.alias' ] # preserve table spelling", result)

    def test_preserves_crlf(self):
        result = retry.transformed(CONFIG.replace(b'\n', b'\r\n'))
        self.assertNotIn(b'\n', result.replace(b'\r\n', b''))

    def test_unknown_or_implicit_provider_is_rejected(self):
        for source in (b'model = "x"\n', b'model_provider = "missing"\n',
                       CONFIG.replace(b'wire_api = "responses"', b'wire_api = "chat"', 1)):
            with self.subTest(source=source[:30]), self.assertRaises(retry.Failure):
                retry.transformed(source)

    def test_unsupported_inline_provider_layout_fails_closed(self):
        with self.assertRaises(retry.Failure):
            retry.transformed(b'model_provider="qq"\nmodel_providers={qq={wire_api="responses"}}\n')


@unittest.skipUnless(hasattr(os, 'geteuid') and os.geteuid() == 0,
                     'Transaction checks require local Linux root; run with WSL -u root')
class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = (self.root / 'admin.toml', self.root / 'public.toml')
        for path, mode in zip(self.paths, (0o600, 0o640)):
            path.write_bytes(CONFIG)
            path.chmod(mode)
        os.chown(self.paths[1], 65534, 65534)
        self.backups = self.root / 'backups'
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(patch.object(retry, 'PATHS', self.paths))
        self.stack.enter_context(patch.object(retry, 'BACKUPS', self.backups))
        self.lease = self.stack.enter_context(patch.object(retry, 'require_lease'))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.addCleanup(self.stack.close)
        self.addCleanup(self.temp.cleanup)

    def apply(self):
        return retry.apply('a' * 32)

    def test_apply_and_rollback_preserve_bytes_and_file_metadata(self):
        before = [(p.read_bytes(), p.stat()) for p in self.paths]
        folder = self.apply()
        self.assertTrue(folder.name.startswith('qq-stream-retries-'))
        for path, (_, old) in zip(self.paths, before):
            self.assertEqual(path.read_bytes(), retry.transformed(CONFIG))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), stat.S_IMODE(old.st_mode))
            self.assertEqual((path.stat().st_uid, path.stat().st_gid), (old.st_uid, old.st_gid))
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / '0.toml').stat().st_mode), 0o600)
        retry.rollback(folder, 'a' * 32)
        self.assertTrue(all(p.read_bytes() == CONFIG for p in self.paths))
        retry.rollback(folder, 'a' * 32)
        self.assertGreaterEqual(self.lease.call_count, 8)

    def test_second_invalid_file_prevents_any_write(self):
        self.paths[1].write_bytes(b'model_provider="unknown"\n')
        with self.assertRaises(retry.Failure):
            self.apply()
        self.assertEqual(self.paths[0].read_bytes(), CONFIG)
        self.assertFalse(self.backups.exists())

    def test_rollback_checks_both_files_before_restoring_either(self):
        folder = self.apply()
        after = self.paths[0].read_bytes()
        self.paths[1].write_bytes(self.paths[1].read_bytes() + b'# subsequent edit\n')
        with self.assertRaisesRegex(retry.Failure, 'config_changed_since_stream_update'):
            retry.rollback(folder, 'a' * 32)
        self.assertEqual(self.paths[0].read_bytes(), after)
        self.assertTrue(self.paths[1].read_bytes().endswith(b'# subsequent edit\n'))

    def test_metadata_drift_blocks_both_restores(self):
        folder = self.apply()
        self.paths[1].chmod(0o600)
        with self.assertRaises(retry.Failure):
            retry.rollback(folder, 'a' * 32)
        self.assertEqual(self.paths[0].read_bytes(), retry.transformed(CONFIG))

    def test_tampered_backup_is_rejected(self):
        folder = self.apply()
        (folder / '1.toml').write_bytes(b'# corrupt\n')
        with self.assertRaisesRegex(retry.Failure, 'backup_digest_mismatch'):
            retry.rollback(folder, 'a' * 32)
        self.assertEqual(self.paths[0].read_bytes(), retry.transformed(CONFIG))

    def test_tampered_manifest_target_is_rejected(self):
        folder = self.apply()
        manifest = folder / 'manifest.json'
        records = json.loads(manifest.read_text())
        records[1]['path'] = str(self.root / 'unrelated.toml')
        manifest.write_text(json.dumps(records))
        with self.assertRaises(retry.Failure):
            retry.rollback(folder, 'a' * 32)

    def test_tampered_manifest_after_digest_is_rejected(self):
        folder = self.apply()
        manifest = folder / 'manifest.json'
        records = json.loads(manifest.read_text())
        records[1]['afterSha256'] = '0' * 64
        manifest.write_text(json.dumps(records))
        with self.assertRaisesRegex(retry.Failure, 'backup_transform_mismatch'):
            retry.rollback(folder, 'a' * 32)

    def test_backup_completion_race_prevents_first_config_write(self):
        real_atomic = retry.atomic

        def concurrent_change(path, content, *args):
            real_atomic(path, content, *args)
            if path.name == 'manifest.json':
                self.paths[1].write_bytes(CONFIG + b'# concurrent change\n')

        with patch.object(retry, 'atomic', side_effect=concurrent_change):
            with self.assertRaisesRegex(retry.Failure, 'config_changed_during_preflight'):
                self.apply()
        self.assertEqual(self.paths[0].read_bytes(), CONFIG)
        self.assertEqual(self.paths[1].read_bytes(), CONFIG + b'# concurrent change\n')

    def test_second_write_failure_restores_first_and_preserves_ownership(self):
        real_atomic = retry.atomic
        failed = False

        def second_write_fails(path, content, *args):
            nonlocal failed
            if path == self.paths[1] and content != CONFIG and not failed:
                failed = True
                raise OSError('synthetic write failure')
            real_atomic(path, content, *args)

        with patch.object(retry, 'atomic', side_effect=second_write_fails):
            with self.assertRaises(OSError):
                self.apply()
        self.assertTrue(failed)
        self.assertTrue(all(p.read_bytes() == CONFIG for p in self.paths))
        self.assertEqual((self.paths[1].stat().st_uid, self.paths[1].stat().st_gid), (65534, 65534))

    def test_fast_backup_namespace_is_rejected(self):
        folder = self.apply()
        unrelated = folder.with_name('qq-native-fast-test')
        folder.rename(unrelated)
        with self.assertRaisesRegex(retry.Failure, 'invalid_backup_path'):
            retry.rollback(unrelated, 'a' * 32)

    def test_symlink_config_is_rejected(self):
        self.paths[1].unlink()
        self.paths[1].symlink_to(self.paths[0])
        with self.assertRaises(retry.Failure):
            self.apply()
        self.assertEqual(self.paths[0].read_bytes(), CONFIG)

    def test_expired_lease_prevents_any_write(self):
        self.lease.side_effect = retry.Failure('lease_not_owned_or_expired')
        with self.assertRaises(retry.Failure):
            self.apply()
        self.assertTrue(all(p.read_bytes() == CONFIG for p in self.paths))
        self.assertFalse(self.backups.exists())


if __name__ == '__main__':
    unittest.main()
