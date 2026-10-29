"""Live-input transport contract, independent of goal and QQ delivery state.

Native streaming input and HAPI steer expose the same receipt contract. Older
workers retain tool-boundary hints, which are never consumption acknowledgments.
"""
from __future__ import annotations


def insertion_mode(run):
    if run.get('input_transport') is not None and run.get('insertion_mode')=='native_steer':
        return 'native_steer'
    if run.get('harness') in ('claude-code', 'deepseek-harness') or str(run.get('session_id', '')).startswith('native:'):
        return 'tool_boundary'
    if run.get('insertion_mode') in ('steer', 'tool_boundary'):
        return run['insertion_mode']
    return 'steer' if run.get('session_id') or run.get('client') is not None else 'tool_boundary'


def same_turn(first, second):
    return (first.get('session_id'), first.get('request_id')) == (second.get('session_id'), second.get('request_id'))


class TurnDelivery:
    def __init__(self, run, operations):
        self.run = dict(run)
        self.operations = operations
        self.mode = insertion_mode(run)
        self.can_steer = self.mode in ('steer','native_steer')

    async def submit(self, payload):
        if self.mode=='native_steer':return await self.run['input_transport'].submit(payload)
        if not self.can_steer:
            raise RuntimeError('执行器通过工具边界读取补充，不支持实时 steer')
        response = await self.run['client'].post(f'/api/sessions/{self.run["session_id"]}/messages', json=payload)
        try:
            if not response.ok:
                raise RuntimeError(f'HTTP {response.status}')
        finally:
            response.release()

    async def poll(self, local_id, uncertain=False):
        if self.mode=='native_steer':return await self.run['input_transport'].poll(local_id,uncertain)
        if not self.can_steer:
            return 'unsupported', uncertain
        client, sid = self.run['client'], self.run['session_id']
        delivery = await self.operations.delivery_state(client, sid, local_id)
        if delivery == 'queued' and not uncertain:
            # Enqueue acceptance alone does not call Codex turn/steer. The RPC
            # below validates expectedTurnId and is never repeated if uncertain.
            steered = await self.operations.steer_queued_message(client, sid, local_id)
            if steered in ('steered', 'invoked'):
                delivery = 'invoked'
            elif steered != 'not_ready':
                uncertain = True
        return delivery, uncertain

    async def settle(self, local_id):
        if self.mode=='native_steer':return await self.run['input_transport'].settle(local_id)
        if not self.can_steer:
            return 'indeterminate'
        return await self.operations.cancel_queued_insertion(self.run['client'], self.run['session_id'], local_id)


def tool_boundary_notice(inbox, before_ids):
    messages = [x for x in inbox.pending() if not x.get('proposed_final')
                and (not x['seen'] or x['message_id'] not in before_ids)]
    cancelled = [key for key in inbox.cancellations if key not in inbox.cancel_notified]
    if not messages and not cancelled:
        return None
    # Only identifiers/counts, not another copy of user text, history or secrets.
    # Bounds match GroupInbox; this cannot grow with tool output size.
    return {'revision': inbox.revision, 'message_ids': [x['message_id'] for x in messages][:64],
            'cancelled_task_ids': cancelled[:128], 'consumed': False,
            'instruction': '本工具已返回，当前窗口有新消息或撤回。下一步先读 qq_group_inbox，'
                           '用 qq_group_reply 接话并更新当前计划，再继续长工具；不要另起任务或重做已有操作。'
                           '这是控制通知，不改变本工具的执行结果，也不证明消息已被读取。'}
