"""Small, deterministic guards; these do not pretend to grade arbitrary answers."""
import re

TIME_QUESTION = re.compile(r'(?:几点|现在.{0,3}时间|当前.{0,3}时间|今天.{0,3}日期|报时|what time)', re.I)
TIME_ONLY = re.compile(r'^(?:(?:现在|当前|今天|北京时间|时间是|日期是|是|为)[：:，,\s]*)*(?:\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}日?[ T，,\s]*)?(?:\d{1,2}[:：时点]\d{1,2}(?:[:：分]\d{1,2}秒?)?分?)(?:\s*(?:UTC|GMT|北京时间|星期[一二三四五六日天]|周[一二三四五六日天]|[+\-]\d{1,2}:?\d{2}|[。.!！]))*$',re.I)


def unrelated_clock_reply(text, requests):
    body = re.sub(r'\[\[(?:/?QQ_REPLY|QQ_MESSAGE:[^\]]+|/QQ_MESSAGE)\]\]', '', text).strip()
    # Include the exact incident format: YYYY年MM月DD日 HH:mm:ss（CST，星期六）。
    remainder=re.sub(r'\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}日?|\d{1,2}[:：时点]\d{1,2}(?:[:：分]\d{1,2}秒?)?分?', '', body)
    remainder=re.sub(r'北京时间|现在|当前|今天|时间|日期|星期[一二三四五六日天]|周[一二三四五六日天]|UTC|GMT|CST|是|为', '', remainder, flags=re.I)
    remainder=re.sub(r'[\s：:，,。.!！()（）+\-0-9]', '', remainder)
    asked=any(TIME_QUESTION.search(re.sub(r'(?:不要|别|禁止|不能|不要再)[^。！？\n]{0,30}(?:报时|时间)[^。！？\n]*','',str(x))) for x in requests)
    return bool((TIME_ONLY.fullmatch(body) or (not remainder and re.search(r'\d[:：时点]\d',body))) and not asked)


def reply_kind(args):
    kind = args.get('kind')
    if kind is None:
        if type(args.get('done')) is not bool:
            raise ValueError('需要 kind 或兼容布尔 done')
        kind = 'final' if args['done'] else 'progress'
    if kind == 'final' and re.search(r'(?:请|等你|需要你).{0,20}(?:发图|发图片|补充|提供|确认)',args.get('text','')):
        kind = 'needs_input'
    if kind not in ('progress','needs_input','final','error'):
        raise ValueError('invalid reply kind')
    return kind


class StoredEvent:
    """An origin-preserving view used only with an authenticated live event.

    Never borrow sender identity from the new event for a historical request.
    """
    def __init__(self, base, message):
        import copy
        self._base, self._message = base, message
        self.unified_msg_origin = message['umo']
        self.message_str = message['text']
        self.message_obj = copy.copy(base.message_obj)
        self.message_obj.message_id = message['message_id']
        self.message_obj.message = []
        self.message_obj.raw_message = {'message_id':message['message_id'],'user_id':message['sender_id'],'time':message['sent_at'],'message':[]}

    def __getattr__(self, name): return getattr(self._base, name)
    def get_sender_id(self): return self._message['sender_id']
    def get_sender_name(self): return self._message['sender_name']
    def get_messages(self): return self.message_obj.message


class ReceiptEvent:
    """Capture OneBot acknowledgements on a private event copy, never a global bot.

    AstrBot's send() discards the return value. Intercept only the copy's
    transport so concurrent people cannot collect one another's receipts.
    """
    def __init__(self,event,on_receipt):
        self.event=event
        self.on_receipt=on_receipt
        self.receipts=[]

    def __getattr__(self,name):return getattr(self.event,name)

    async def send(self,chain):
        import copy
        original=self.event
        while isinstance(original,StoredEvent):original=original._base
        if not hasattr(original,'bot'):
            await self.event.send(chain)
            receipt={'transport':'acknowledged'}
            self.receipts.append(receipt);self.on_receipt(receipt)
            return
        owner=self
        class BotProxy:
            def __getattr__(self,name):
                method=getattr(original.bot,name)
                if name not in ('send','call_action','send_group_msg','send_private_msg'):
                    return method
                async def call(*args,**kwargs):
                    result=await method(*args,**kwargs)
                    receipt={'transport':'onebot','action':name}
                    if isinstance(result,dict):
                        for key in ('message_id','id','retcode','status'):
                            if key in result:receipt[key]=result[key]
                    owner.receipts.append(receipt);owner.on_receipt(receipt)
                    if not (type(receipt.get('message_id')) in (int, str)
                            and str(receipt['message_id']).strip()
                            and receipt.get('retcode', 0) == 0
                            and receipt.get('status', 'ok') in ('ok', 'success')):
                        raise RuntimeError('QQ 发送未取得有效消息回执，送达结果未确认；请先核对 QQ 记录，不要自动重发')
                    return result
                return call
        isolated=copy.copy(original)
        isolated.bot=BotProxy()
        previous_count = len(self.receipts)
        await isolated.send(chain)
        if len(self.receipts) == previous_count:
            raise RuntimeError('QQ 适配器没有返回本次发送的消息回执，送达结果未确认；请先核对 QQ 记录')
