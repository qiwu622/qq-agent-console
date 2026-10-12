import React from 'react';
import { Task } from '../types/task';

const duration = (value: number | null | undefined) => {
  if (value == null || !Number.isFinite(value)) return '尚无记录';
  if (value < 1000) return `${Math.round(value)} ms`;
  if (value < 60000) return `${(value / 1000).toFixed(1)} 秒`;
  return `${Math.floor(value / 60000)} 分 ${Math.round(value % 60000 / 1000)} 秒`;
};
const phases: Record<string, string> = {
  queued: '等待调度',
  preparing: '准备执行', waiting_model: '等待模型', executing: '执行中',
  retrying: '等待再次连接',
  awaiting_delivery: '等待 QQ 送达', completed: '已结束', blocked: '受阻', unknown: '阶段未知',
};

export const TaskTiming: React.FC<{ task: Task }> = ({ task }) => (
  <section className="space-y-3" data-testid="task-timing">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-xs font-semibold text-console-400">执行耗时</h3>
      <span className="text-xs text-console-400">{phases[task.timing?.phase || 'unknown'] || '阶段未知'}</span>
    </div>
    <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
      {[
        ['总耗时', task.timing?.totalMs], ['等待调度', task.timing?.queueMs],
        ['准备执行', task.timing?.preparationMs], ['执行耗时', task.timing?.executionMs],
        ['首个输出', task.timing?.timeToFirstOutputMs], ['QQ 送达', task.timing?.deliveryMs],
      ].map(([label, value]) => <div key={String(label)} className="p-3 bg-console-950 rounded border border-console-800">
        <p className="text-[11px] text-console-500">{label}</p>
        <p className="text-sm font-mono text-console-200 mt-1">{duration(value as number | null | undefined)}</p>
      </div>)}
    </div>
    <div className="text-xs text-console-400 space-y-1">
      <p>工具调用：{task.timing?.toolCallCount ?? '尚无记录'} · 执行器提交：{task.timing?.runtimeSubmissionCount ?? '尚无记录'}</p>
      {task.timing?.phase === 'retrying' && <p className="text-amber-300">
        服务暂不可用，等待第 {task.timing.retryAttempt ?? '—'} 次重试
        {task.timing.nextRetryAt && `（预计 ${new Date(task.timing.nextRetryAt).toLocaleTimeString('zh-CN')}）`}。此状态不表示任务已完成。
      </p>}
      <p className="text-[11px] text-console-500">首个输出包含执行器事件等待，不代表模型首 token；执行器提交次数不等于模型调用轮数。</p>
      {task.timing?.sharedRun && <p className="text-amber-300">本任务与其他请求共享执行轮次，执行耗时包含该轮的共同处理时间。</p>}
      {task.timing?.unknownReason && <p>{task.timing.unknownReason}</p>}
      {!task.timing && <p>此记录尚无分段耗时，不会从更新时间推测。</p>}
      {task.executionProfile && <p className="font-mono break-all">实际配置 v{task.executionProfile.profileVersion} · {task.executionProfile.providerId} / {task.executionProfile.modelId} / {task.executionProfile.harnessId}</p>}
    </div>
  </section>
);
