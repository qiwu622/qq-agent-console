"""Send an already selected QQ favorite through the durable reply path only."""
import asyncio
import types
import unittest
from unittest.mock import patch

import test_group_concurrency as base


class EmojiReplyTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown = base.GroupConcurrencyTests.asyncTearDown
    submit = base.GroupConcurrencyTests.submit
    drain = base.GroupConcurrencyTests.drain

    async def exercise(self, sender='alice', group='123', text='', lose_receipt=False):
        self.plugin.config.update(group_live_inbox=True, private_live_inbox=True)
        event = base.Event(1, sender=sender, group=group, text='哈哈哈太好笑了')
        if not group:
            event.unified_msg_origin = 'qq:FriendMessage:' + sender
            event.get_session_id = lambda: sender
        async def select(umo, emoji_id):
            self.assertEqual(umo, event.unified_msg_origin)
            if emoji_id != 'a'*24:
                raise ValueError('unknown favorite')
            return 'https://gxh.vip.qq.com/known.gif'
        self.plugin.favorite_emoji_service = types.SimpleNamespace(emoji_url=select)
        class Image:
            @staticmethod
            def fromURL(url):
                return types.SimpleNamespace(url=url)
        self.image_patch = patch.object(base.namespace['Comp'], 'Image', Image, create=True)
        self.image_patch.start()
        self.addCleanup(self.image_patch.stop)
        if lose_receipt:
            async def send(chain):
                event.sent.append(chain)
                raise TimeoutError('simulated QQ receipt loss')
            event.send = send
        async def run(**kwargs):
            args = dict(message_id='1', reply_id='meme', text=text, kind='final', emoji_id='a'*24)
            with self.assertRaises(ValueError):
                await self.plugin._call_qq_tool(event.unified_msg_origin, 'qq_group_reply', {**args, 'message_id':'foreign'})
            with self.assertRaises(ValueError):
                await self.plugin._call_qq_tool(event.unified_msg_origin, 'qq_group_reply', {**args, 'emoji_id':'b'*24})
            try:
                for _ in range(2):
                    await self.plugin._call_qq_tool(event.unified_msg_origin, 'qq_group_reply', args)
            except TimeoutError:
                with self.assertRaises(RuntimeError):
                    await self.plugin._call_qq_tool(event.unified_msg_origin, 'qq_group_reply', args)
                raise
            return base.runtime_mod.BridgeResult(text='GROUP_DONE', terminal=True, session_id='mock', turn_id='meme-turn')
        self.plugin.runtime.run = run
        self.submit(event)
        await self.drain()
        image_chains = [c for c in event.sent if any(getattr(p,'url',None) for p in c.chain)]
        self.assertEqual(len(image_chains), 1)
        if group:
            self.assertEqual(image_chains[0].chain[0].id, '1')
        task = self.plugin._conversation_state().list(event.unified_msg_origin, include_conversations=True)[0]
        self.assertEqual(task['status'], 'blocked' if lose_receipt else 'completed')
        if not lose_receipt:
            self.assertEqual(len(event.sent), 2 if text else 1)

    async def test_group_image_only_is_deduplicated_and_completes(self):
        await self.exercise()

    async def test_text_and_image_go_to_admin_private(self):
        await self.exercise('admin', '', '笑死，我也绷不住了')

    async def test_public_private_image_only(self):
        await self.exercise('alice', '')

    async def test_lost_image_receipt_is_not_retried_or_marked_complete(self):
        await self.exercise(lose_receipt=True)


if __name__ == '__main__':
    unittest.main()
