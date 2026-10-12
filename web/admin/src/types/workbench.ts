import { Task } from './task';

export interface ActionItem {
  id: string;
  type: 'approval_required' | 'missing_attachment' | 'delivery_unknown' | 'delivery_failed' | 'stale_worker';
  title: string;
  description: string;
  taskId?: string;
  conversationId?: string;
  severity: 'high' | 'medium' | 'low';
  createdAt: string;
  actionLabel: string;
  actionType: 'approve' | 'recheck_delivery' | 'view_task' | 'fix_attachment';
}

export interface ComponentHealth {
  id?: string;
  name: string;
  status: 'healthy' | 'warning' | 'degraded' | 'stale' | 'offline' | 'unknown';
  lastCheckTime: string;
  summary: string;
  metrics?: Record<string, string | number>;
  actionRequired?: boolean;
  actionLabel?: string;
  reasonCode?: string;
  latencyMs?: number | null;
}

export interface OverviewCounts {
  activeTasks: number;
  actionRequired: number;
  componentActionRequired?: number;
  todayTasksTotal: number;
  activeConversations: number;
  registeredProviders: number;
  healthyNodes: number;
}

export interface OverviewData {
  counts: OverviewCounts;
  actionItems: ActionItem[];
  actionItemsTotal?: number;
  activeTasks: Task[];
  componentHealth: ComponentHealth[];
  observedAt: string;
  reportingTimezone?: string;
  reportingDate?: string;
}
