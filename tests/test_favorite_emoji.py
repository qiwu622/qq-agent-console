from __future__ import annotations

import hashlib
import json
import importlib.util
import types
import unittest
import uuid
from pathlib import Path


ROOT = (
    Path(__file__).resolve().parents[1]
    / "plugin"
    / "astrbot_plugin_codex_qq_bridge"
)
spec = importlib.util.spec_from_file_location(
    "favorite_emoji_under_test",
    ROOT / "favorite_emoji.py",
)
module = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(module)
QQFavoriteEmojiService = module.QQFavoriteEmojiService
TOOL_NAME = module.TOOL_NAME


class FavoriteEmojiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1] / ".test-tmp" / "favorite-tests"
        self.outbox = self.root / "outbox"
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.downloads: list[Path] = []
        self.calls: list[tuple[str, dict]] = []
        self.download_count = 0
        self.remote_size = 0
        self.fail_add = False
        self.confirm = True
        self.last_md5 = ""
        self.download_bytes = b"\x89PNG\r\n\x1a\n" + b"valid-image"
        self.detected_image = True
        self.favorites = ['https://gxh.vip.qq.com/test/happy.gif', 'https://p.qpic.cn/test/cat.png']
        self.run = {
            "event": types.SimpleNamespace(bot=object()),
            "client": object(),
            "session_id": "session-1",
            "workspace": "/workspace",
        }

    def tearDown(self):
        for path in self.downloads:
            path.unlink(missing_ok=True)
        for path in self.outbox.iterdir():
            path.unlink(missing_ok=True)

    async def _download(self, _client, _sid, path):
        self.download_count += 1
        suffix = Path(path).suffix
        downloaded = self.root / f"download-{uuid.uuid4().hex}{suffix}"
        downloaded.write_bytes(self.download_bytes)
        self.downloads.append(downloaded)
        return str(downloaded), Path(path).name, self.detected_image

    async def _size(self, _client, _sid, _path):
        return self.remote_size

    async def _onebot(self, _bot, action, **kwargs):
        self.calls.append((action, kwargs))
        if action == "add_custom_face":
            if self.fail_add:
                raise RuntimeError("NapCat rejected add_custom_face")
            self.last_md5 = kwargs["md5"]
            return {"result": 0}
        if action == "fetch_custom_face_detail":
            return [{"md5": self.last_md5.upper()}] if self.confirm and self.last_md5 else []
        if action == 'fetch_custom_face':
            return self.favorites
        raise AssertionError(action)

    def _service(self, resolver=None, **kwargs):
        return QQFavoriteEmojiService(
            run_resolver=resolver or (lambda umo: self.run if umo == "qq:group:1" else None),
            outbox_dir=self.outbox,
            outbox_host_dir="/root/data/plugin_data/bridge/outbox",
            download_file=self._download,
            get_file_size=self._size,
            onebot_caller=self._onebot,
            verification_attempts=1,
            verification_delay=0,
            **kwargs,
        )

    async def test_tool_is_visible_only_during_an_active_hapi_run(self):
        service = self._service()
        self.assertEqual(service.list_tools("inactive"), [])
        self.assertEqual(service.list_tools("qq:group:1")[0]["name"], TOOL_NAME)
        with self.assertRaises(RuntimeError):
            await service.call_tool("inactive", TOOL_NAME, {"path": "/workspace/a.png"})

    async def test_read_preview_and_selection_never_send_or_collect(self):
        service = self._service()
        page = json.loads((await service.call_tool('qq:group:1', module.LIST_TOOL, {'limit': 1}))['text'])
        self.assertEqual(page['total'], 2)
        self.assertEqual(page['next_offset'], 1)
        selected = page['items'][0]
        preview = await service.call_tool('qq:group:1', module.PREVIEW_TOOL, {'emoji_id': selected['emoji_id']})
        self.assertEqual(preview['image_urls'], [self.favorites[0]])
        self.assertEqual(await service.emoji_url('qq:group:1', selected['emoji_id']), self.favorites[0])
        self.assertTrue(all(name == 'fetch_custom_face' for name, _ in self.calls))
        self.assertEqual(self.download_count, 0)

    async def test_catalog_rejects_local_or_untrusted_urls_and_deduplicates(self):
        self.favorites += [self.favorites[0], 'file:///etc/passwd', 'http://127.0.0.1/a.png',
                           'https://qq.com.evil.test/a.png', 'https://user:password@qq.com/a.png', None]
        entries = await self._service()._favorites('qq:group:1')
        self.assertEqual(len(entries), 2)

    async def test_removed_or_forged_emoji_and_expired_run_are_rejected(self):
        service = self._service()
        chosen = (await service._favorites('qq:group:1'))[0]['emoji_id']
        self.favorites = []
        for emoji in (chosen, 'not-a-real-id'):
            with self.assertRaises(ValueError):
                await service.emoji_url('qq:group:1', emoji)
        with self.assertRaises(RuntimeError):
            await service.call_tool('inactive', module.LIST_TOOL, {})

    async def test_empty_unconfirmed_and_invalid_pages(self):
        service = self._service()
        self.favorites = []
        result = json.loads((await service.call_tool('qq:group:1', module.LIST_TOOL, {}))['text'])
        self.assertEqual(result['items'], [])
        self.assertIsNone(result['next_offset'])
        self.favorites = {'error': 'disconnected'}
        with self.assertRaises(RuntimeError):
            await service.call_tool('qq:group:1', module.LIST_TOOL, {})
        for args in ({'limit': 1000}, {'offset': -1}, {'limit': True}):
            with self.assertRaises(ValueError):
                await service.call_tool('qq:group:1', module.LIST_TOOL, args)

    async def test_rejects_paths_outside_active_workspace(self):
        service = self._service()
        for path in ("relative.png", "/workspace/../secret.png", "/workspace-other/a.png"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                await service.call_tool("qq:group:1", TOOL_NAME, {"path": path})
        self.assertEqual(self.download_count, 0)

    async def test_rejects_fake_image_and_downloaded_file_over_limit(self):
        self.download_bytes = b"this is not an image"
        service = self._service()
        with self.assertRaisesRegex(ValueError, "supported image"):
            await service.call_tool(
                "qq:group:1", TOOL_NAME, {"path": "/workspace/fake.png"}
            )
        self.assertEqual(self.calls, [])

        self.download_bytes = b"\x89PNG\r\n\x1a\n" + (b"x" * 40)
        service = self._service(max_bytes=32)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            await service.call_tool(
                "qq:group:1", TOOL_NAME, {"path": "/workspace/large.png"}
            )
        self.assertEqual(self.calls, [])
        self.assertTrue(all(not path.exists() for path in self.downloads))

    async def test_rejects_non_image_extension_and_oversized_file_before_download(self):
        service = self._service()
        with self.assertRaises(ValueError):
            await service.call_tool(
                "qq:group:1", TOOL_NAME, {"path": "/workspace/not-image.txt"}
            )
        self.remote_size = 10 * 1024 * 1024 + 1
        with self.assertRaises(ValueError):
            await service.call_tool(
                "qq:group:1", TOOL_NAME, {"path": "/workspace/too-large.png"}
            )
        self.assertEqual(self.download_count, 0)

    async def test_napcat_failure_is_not_reported_as_success_and_temp_files_are_removed(self):
        self.fail_add = True
        service = self._service()
        with self.assertRaisesRegex(RuntimeError, "NapCat rejected"):
            await service.call_tool(
                "qq:group:1", TOOL_NAME, {"path": "/workspace/sticker.png"}
            )
        self.assertEqual(list(self.outbox.iterdir()), [])
        self.assertTrue(self.downloads)
        self.assertTrue(all(not path.exists() for path in self.downloads))

    async def test_missing_md5_on_readback_is_not_reported_as_success(self):
        self.confirm = False
        service = self._service()
        with self.assertRaisesRegex(RuntimeError, "did not return"):
            await service.call_tool(
                "qq:group:1", TOOL_NAME, {"path": "/workspace/sticker.png"}
            )
        self.assertEqual([name for name, _ in self.calls], [
            "add_custom_face",
            "fetch_custom_face_detail",
        ])
        self.assertEqual(list(self.outbox.iterdir()), [])

    async def test_success_is_md5_verified_and_all_staging_files_are_removed(self):
        service = self._service()
        result = await service.call_tool(
            "qq:group:1", TOOL_NAME, {"path": "/workspace/sticker.png"}
        )
        self.assertIn("回读确认", result["text"])
        add_args = self.calls[0][1]
        expected = hashlib.md5(self.download_bytes).hexdigest()
        self.assertEqual(add_args["md5"], expected)
        self.assertTrue(add_args["file"].startswith("/root/data/"))
        self.assertEqual(add_args["is_origin"], True)
        self.assertEqual(list(self.outbox.iterdir()), [])
        self.assertTrue(all(not path.exists() for path in self.downloads))


if __name__ == "__main__":
    unittest.main()
