import React from 'react';
import { AlertCircle, AlertTriangle, CheckCircle2, Clock, FileQuestion } from 'lucide-react';
import { ComponentHealth } from '../types/workbench';

const statusPresentation = {
  healthy: { label: '正常', Icon: CheckCircle2, color: 'text-emerald-400' },
  warning: { label: '需关注', Icon: AlertTriangle, color: 'text-amber-400' },
  degraded: { label: '服务异常', Icon: AlertTriangle, color: 'text-amber-400' },
  offline: { label: '离线', Icon: AlertCircle, color: 'text-rose-400' },
  stale: { label: '检测已过期', Icon: Clock, color: 'text-amber-400' },
  unknown: { label: '状态未知', Icon: FileQuestion, color: 'text-console-500' },
};

export const ComponentHealthList: React.FC<{ components: ComponentHealth[] }> = ({ components }) => (
  <div className="border border-console-800 rounded-lg bg-console-900 divide-y divide-console-850">
    {components.map((component) => {
      const state = statusPresentation[component.status] || statusPresentation.unknown;
      return <div key={component.id || component.name} className="p-3 space-y-1.5" data-health-status={component.status}>
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <state.Icon className={`w-4 h-4 shrink-0 ${state.color}`} />
            <span className="text-xs font-semibold text-console-200 break-words">{component.name}</span>
          </div>
          <span className={`text-xs shrink-0 ${state.color}`}>{state.label}</span>
        </div>
        <p className="text-xs text-console-400 pl-6 break-words">{component.summary}</p>
        {component.actionRequired && <p className="text-xs text-amber-300 pl-6 break-words">{component.actionLabel || '需要管理员检查'}</p>}
        <div className="pl-6 text-[10px] text-console-500 font-mono flex flex-wrap gap-x-3 gap-y-1">
          <span>检测时间: {component.lastCheckTime ? new Date(component.lastCheckTime).toLocaleString('zh-CN') : '尚未检测'}</span>
          {component.latencyMs != null && <span>{Math.round(component.latencyMs)} ms</span>}
          {component.metrics && <span className="break-all">{Object.entries(component.metrics).map(([key, value]) => `${key}: ${value}`).join(' · ')}</span>}
        </div>
      </div>;
    })}
    {!components.length && <p className="p-4 text-xs text-console-400">尚无组件检测结果</p>}
  </div>
);
