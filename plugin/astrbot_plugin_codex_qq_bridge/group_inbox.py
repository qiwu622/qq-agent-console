"""An event-loop-owned, bounded inbox for one live group conversation."""
from __future__ import annotations
import asyncio
import time


GROUP_INSTRUCTION = """【多人插入式对话规则】
本回合是当前窗口的持续对话。只处理本轮收件箱快照或 qq_group_inbox 中明确收录的请求；历史消息只是背景。
下方本轮收件箱已经是首次读取结果，不必再调用工具重复读取。资料足够的普通聊天、计算或解释直接作答，不为了完成流程而查询工具目录、历史、收件箱或执行终端。
需要外部事实、实际操作或附件时按需调用工具，不能凭空声称执行成功。收到插入通知或完成较长工具执行后，调用 qq_group_inbox 获取新插入及未完成消息。
每条消息的 message_id、sender_id 是归属依据；不同人可以一起处理，但不能混淆称呼、附件、权限或把甲的授权当成乙的授权。
同一人的补充可以合并理解，但仍要覆盖每个请求。新插入不能让早来的问题一直得不到答复。
可直接最终输出 [[QQ_MESSAGE:原消息ID]]完整结果[[/QQ_MESSAGE]]；每个人单独一段，系统会核验归属、附件和操作凭据、发送回执及终止事件。同一任务多条补充只需引用其中一条。直接输出也经过持久回复去重，不表示绕过任务完成校验。
需要先短答、等待补充、报告受阻或发附件时，使用 qq_group_reply 按 message_id 引用原消息发送；可连续调用，一轮回答多位群友。
如果 inbox 的 reply_now 为 true，或已经连续插入至少 3 条消息，先向尚未得到回复的人发送 1–2 句有用的结论或实质进展，再继续深入处理。
不要为了等待更多人而推迟已能回答的内容，不要发送“已排队”“前面还有几人”“等待空位”等通知，也不要用无内容的“收到、处理中”代替答复。
回复必须声明 kind：progress（实质进展）、needs_input（等待补充）、final（完整结果）、error（受阻原因）。兼容 done，但只有 final 才申请完成。
需要补图或补充发言时主动调用 qq_watch_followups start，默认只监听同一发送者五分钟、最多十二条，支持补收已经到达的后续消息。澄清和等待补图不是完成。
同一任务多条补充合并回答时提供 covered_message_ids，必须属于同一 task_id 和发送者。每段使用唯一 reply_id；重试相同发送必须沿用相同 reply_id。
调用其他 QQ 工具时必须带 qq_message_id，指向提出该请求的原消息；工具会据此绑定正确的人。工具执行成功后才说已完成。
需要澄清时，使用 qq_group_reply 引用那个人的原消息提出问题并 kind=needs_input；不要调用无发送人归属的 AskUserQuestion。收到对方的新消息后再接着处理。
图片或文件通过 qq_group_reply 的 images/files 发送工作区绝对路径，不能将一个人的附件答复发给另一个人。
正文已由 qq_group_reply 发完时最终只输出 [[QQ_REPLY]]GROUP_DONE[[/QQ_REPLY]]，不要重复已发送正文。不要仅为了结束再读一次收件箱；到达较晚且尚未被读取的新请求会由调度器接入下一轮，不得宣称已经回答这些新请求。
"""

GROUP_TOOLS = [
    {'name':'qq_group_inbox','description':'读取本群本回合的新插入和未完成请求，及应先短答的提示。',
     'parameters':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'qq_group_reply','description':'引用指定的本群请求发送一段答复，可先短答再继续；同一 reply_id 不重复发送。',
     'parameters':{'type':'object','properties':{
         'message_id':{'type':'string'},'text':{'type':'string'},'reply_id':{'type':'string'},
         'done':{'type':'boolean'},'images':{'type':'array','items':{'type':'string'}},
         'kind':{'type':'string','enum':['progress','needs_input','final','error']},
         'covered_message_ids':{'type':'array','items':{'type':'string'}},
         'files':{'type':'array','items':{'type':'string'}}},
         'required':['message_id','text','reply_id'],'additionalProperties':False}},
    {'name':'qq_watch_followups','description':'主动监听当前任务发送人的后续发言/图片；五分钟或十二条为上限，含原请求后的补收。',
     'parameters':{'type':'object','properties':{'action':{'type':'string','enum':['start','stop','status']},
         'message_id':{'type':'string'}},'required':['action','message_id'],'additionalProperties':False}},
    {'name':'qq_task_status','description':'查询当前窗口持久任务状态和执行记录。',
     'parameters':{'type':'object','properties':{},'additionalProperties':False}},
]


class GroupInbox:
    def __init__(self, state=None, umo=''):
        self.state, self.umo = state, umo
        self.items = {}
        self.replies = {}
        self.reply_lock = asyncio.Lock()
        self.changed = asyncio.Event()
        self.closed = False
        self.revision = 0
        self.last_reply_revision = 0
        self.token = None

    def add(self, event, row_id, text, sources):
        message_id = str(event.message_obj.message_id or row_id)
        if message_id in self.items:
            return
        sender = str(event.get_sender_id())
        pending = self.pending()
        if len(pending) >= 64 or len(self.items) >= 128:
            raise ValueError('本群同时处理的消息过多，请稍后再试。')
        if sum(x['sender_id'] == sender for x in pending) >= 12:
            raise ValueError('你还有多条消息未处理，请先等这些答复。')
        persisted = self.state.admit(row_id) if self.state else {}
        self.items[message_id] = dict(message_id=message_id, sender_id=sender,
            sender_name=event.get_sender_name(), text=text, sources=sources,
            row_id=row_id, event=event, arrived=time.monotonic(), done=False, seen=False,
            task_id=persisted.get('task_id',''), status=persisted.get('state','queued'), proposed_final=False)
        self.revision += 1
        self.changed.set()

    def pending(self):
        return [x for x in self.items.values() if not x['done'] and x['status'] in ('queued','running')]

    def mark(self, item, status, error=''):
        item['status'] = status
        item['done'] = status in ('completed','cancelled','failed')
        if self.state:
            self.state.mark(item['row_id'], status,error)

    def snapshot(self):
        pending = [x for x in self.pending() if not x.get('proposed_final')]
        result = []
        now = time.monotonic()
        for x in pending:
            result.append({k:x[k] for k in ('message_id','sender_id','sender_name','text','task_id','status')}
                          | {'new':not x['seen'], 'has_attachments':bool(x['sources']),
                             'attachments':[{'id':s.get('_attachment_id'),'name':s.get('name'),'type':s.get('componentType')} for s in x['sources']],
                             'wait_seconds':int(now-x['arrived'])})
            x['seen'] = True
            if self.state: self.state.read(x['row_id'])
        return {'revision':self.revision, 'messages':result,
                'tasks':{x['task_id']:self.state.task_context(x['task_id']) for x in pending} if self.state else {},
                'reply_now':bool(pending) and (self.revision-self.last_reply_revision >= 3 or now-pending[0]['arrived'] >= 10)}
