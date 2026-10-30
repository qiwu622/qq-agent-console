"""Compatibility contract with synthetic AstrBot events; no live QQ send."""
import asyncio
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from plugin.astrbot_plugin_codex_qq_bridge import messages as M
from plugin.astrbot_plugin_codex_qq_bridge.reply_contract import ReceiptEvent


class APlain:
    def __init__(self,text):self.text=text
class AAt:
    def __init__(self,qq):self.qq=qq
class AReply:
    def __init__(self,id):self.id=id
class AFile:
    def __init__(self,**kw):self.__dict__.update(kw);self.file_=kw.get('file')
class AImage:
    @classmethod
    def fromURL(cls,url):return types.SimpleNamespace(url=url)
class AChain:
    def __init__(self,chain=None):self.chain=chain or []
    def file_image(self,path):self.chain.append(types.SimpleNamespace(file=path));return self


event_module=types.ModuleType('astrbot.api.event');event_module.MessageChain=AChain
components=types.ModuleType('astrbot.api.message_components')
for key,value in dict(Plain=APlain,At=AAt,Reply=AReply,File=AFile,Image=AImage).items():setattr(components,key,value)
sys.modules['astrbot']=types.ModuleType('astrbot');sys.modules['astrbot.api']=types.ModuleType('astrbot.api')
sys.modules['astrbot.api.event']=event_module;sys.modules['astrbot.api.message_components']=components
from plugin.astrbot_plugin_codex_qq_bridge.astrbot_adapter import AstrBotEvent, AstrBotContext


class RawEvent:
    def __init__(self,mid,bot):
        self.bot=bot;self.mid=mid;self.chains=[]
        self.message_obj=types.SimpleNamespace(message_id=mid,message=[AReply('original'),AAt('900')])
    def get_messages(self):return self.message_obj.message
    async def send(self,chain):
        self.chains.append(chain)
        await self.bot.call_action('send_group_msg',message_id=self.mid,message=chain.chain)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_neutral_and_existing_plugin_chains_share_receipt_isolation(self):
        class Bot:
            async def call_action(self,action,**kwargs):
                await asyncio.sleep(0)
                return {'message_id':kwargs['message_id']}
        bot=Bot();raw=[RawEvent('1',bot),RawEvent('2',bot)]
        receipts=[[],[]]
        events=[ReceiptEvent(AstrBotEvent(event),receipts[i].append) for i,event in enumerate(raw)]
        await asyncio.gather(events[0].send(M.MessageChain().message('first')),
                             events[1].send(AChain([APlain('from third party tool')])))
        self.assertEqual([r[0]['message_id'] for r in receipts],['1','2'])
        self.assertIs(raw[0].bot,bot);self.assertIs(raw[1].bot,bot)
        self.assertIsInstance(raw[0].chains[0].chain[0],APlain)
        adapted=AstrBotEvent(raw[0])
        self.assertIsInstance(adapted.get_messages()[0],M.Reply)
        self.assertIsInstance(adapted.get_messages()[1],M.At)

    async def test_restored_events_return_through_adapter(self):
        raw=RawEvent('3',None)
        platform=types.SimpleNamespace(create_event=lambda message:raw)
        context=AstrBotContext(types.SimpleNamespace(get_platform_inst=lambda _:platform))
        self.assertIsInstance(context.get_platform_inst('qq').create_event({}),AstrBotEvent)


if __name__=='__main__':unittest.main()
