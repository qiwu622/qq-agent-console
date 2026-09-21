import React from 'react';
import {
  TaskExecutionStatus,
  TaskResultStatus,
  TaskDeliveryStatus,
} from '../types/task';
import { HarnessAvailability } from '../types/model';

interface BadgeProps {
  children: React.ReactNode;
  variant?: 'default' | 'neutral' | 'success' | 'warning' | 'danger' | 'info' | 'accent';
  size?: 'sm' | 'md';
  className?: string;
}

export const Badge: React.FC<BadgeProps> = ({
  children,
  variant = 'neutral',
  size = 'sm',
  className = '',
}) => {
  const variantStyles = {
    neutral: 'bg-console-800 text-console-300 border-console-700',
    default: 'bg-console-750 text-console-200 border-console-600',
    success: 'bg-emerald-950/80 text-emerald-300 border-emerald-800/80',
    warning: 'bg-amber-950/80 text-amber-300 border-amber-800/80',
    danger: 'bg-rose-950/80 text-rose-300 border-rose-800/80',
    info: 'bg-sky-950/80 text-sky-300 border-sky-800/80',
    accent: 'bg-accent-muted text-accent border-accent-border',
  };

  const sizeStyles = {
    sm: 'text-xs px-2 py-0.5',
    md: 'text-sm px-2.5 py-1',
  };

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded font-mono font-medium border ${variantStyles[variant]} ${sizeStyles[size]} ${className}`}
    >
      {children}
    </span>
  );
};

export const ExecutionStatusBadge: React.FC<{ status: TaskExecutionStatus }> = ({ status }) => {
  switch (status) {
    case 'waiting': return <Badge variant="warning">等待补充 (waiting)</Badge>;
    case 'blocked': return <Badge variant="danger">受阻 (blocked)</Badge>;
    case 'recovering': return <Badge variant="warning">恢复中 (recovering)</Badge>;
    case 'delegated': return <Badge variant="info">已委派 (delegated)</Badge>;
    case 'running':
      return (
        <Badge variant="info">
          <span className="w-1.5 h-1.5 rounded-full bg-sky-400 animate-pulse" />
          运行中 (running)
        </Badge>
      );
    case 'pending_approval':
      return (
        <Badge variant="warning">
          <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
          待人工审批 (pending_approval)
        </Badge>
      );
    case 'completed':
      return (
        <Badge variant="success">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
          已完成 (completed)
        </Badge>
      );
    case 'failed':
      return (
        <Badge variant="danger">
          <span className="w-1.5 h-1.5 rounded-full bg-rose-400" />
          异常中止 (failed)
        </Badge>
      );
    case 'stopped':
      return (
        <Badge variant="neutral">
          <span className="w-1.5 h-1.5 rounded-full bg-console-500" />
          已终止 (stopped)
        </Badge>
      );
    case 'pending':
    default:
      return (
        <Badge variant="neutral">
          <span className="w-1.5 h-1.5 rounded-full bg-console-400" />
          排队中 (pending)
        </Badge>
      );
  }
};

export const ResultStatusBadge: React.FC<{ status: TaskResultStatus }> = ({ status }) => {
  switch (status) {
    case 'success':
      return <Badge variant="success">执行成功 (success)</Badge>;
    case 'partial':
      return <Badge variant="warning">部分达成 (partial)</Badge>;
    case 'failure':
      return <Badge variant="danger">执行失败 (failure)</Badge>;
    case 'none':
    default:
      return <Badge variant="neutral">未产出 (none)</Badge>;
  }
};

export const DeliveryStatusBadge: React.FC<{ status: TaskDeliveryStatus }> = ({ status }) => {
  switch (status) {
    case 'delivered':
      return <Badge variant="success">QQ 已确认送达 (delivered)</Badge>;
    case 'pending':
      return <Badge variant="info">QQ 正在投递 (pending)</Badge>;
    case 'unknown':
      return (
        <Badge variant="warning">
          <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
          送达状态未知 (unknown)
        </Badge>
      );
    case 'failed':
      return <Badge variant="danger">QQ 投递失败 (failed)</Badge>;
    default:
      return <Badge variant="neutral">{status}</Badge>;
  }
};

export const HarnessAvailabilityBadge: React.FC<{ availability: HarnessAvailability }> = ({
  availability,
}) => {
  switch (availability) {
    case 'ready':
      return <Badge variant="success">已就绪 (ready)</Badge>;
    case 'planned':
      return <Badge variant="warning">尚未接入 (planned)</Badge>;
    case 'not_installed':
      return <Badge variant="danger">未安装适配器 (not_installed)</Badge>;
    case 'not_connected':
      return <Badge variant="neutral">执行器离线 (not_connected)</Badge>;
  }
};
