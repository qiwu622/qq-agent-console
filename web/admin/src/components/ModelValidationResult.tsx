import React from 'react';
import { ModelValidation } from '../types/model';
import { Badge } from './Badge';

export const ModelValidationResult: React.FC<{ result?: ModelValidation | null }> = ({ result }) => (
  <section className="rounded border border-console-750 bg-console-950 p-3 space-y-2" data-testid="model-validation-result">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <span className="text-xs font-semibold text-console-300">接口能力验证</span>
      <Badge variant={result?.status === 'passed' ? 'success' : result?.status === 'failed' || result?.status === 'interrupted' ? 'danger' : 'neutral'}>
        {result ? ({ queued: '等待验证', running: '验证中', passed: '文字与工具通过', failed: '验证失败', interrupted: '验证中断', stale: '配置已变更，需重新验证' })[result.status] : '尚未验证'}
      </Badge>
    </div>
    {result?.checks.map(check => <div key={check.capability} className="text-xs space-y-0.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-console-300">{({ text: '文字对话', tools: '工具调用', images: '图片识别' })[check.capability]}</span>
        <span className={check.status === 'passed' ? 'text-emerald-400' : 'text-rose-400'}>{check.status === 'passed' ? '通过' : '失败'} · {(check.durationMs / 1000).toFixed(1)} 秒</span>
      </div>
      <p className="text-console-500 break-words">{check.message}</p>
    </div>)}
    <p className="text-[11px] text-console-500 leading-relaxed">模型发现仅列出名称。这里验证服务商接口；实际 Harness 是否采用配置，以新任务的执行回执为准。</p>
    {result?.completedAt && <p className="text-[10px] text-console-500">验证时间：{new Date(result.completedAt).toLocaleString('zh-CN')}</p>}
  </section>
);
