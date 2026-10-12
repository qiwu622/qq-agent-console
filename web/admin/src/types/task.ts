export type TaskExecutionStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'failed'
  | 'stopped'
  | 'waiting'
  | 'blocked'
  | 'recovering'
  | 'delegated'
  | 'pending_approval';

export type TaskResultStatus = 'none' | 'success' | 'failure' | 'partial';

export type TaskDeliveryStatus = 'delivered' | 'pending' | 'unknown' | 'failed';

export interface TaskAttachment {
  id: string;
  name: string;
  type: 'image' | 'file' | 'code';
  url: string;
  thumbnailUrl?: string;
  sizeBytes: number;
  mimeType: string;
  caption?: string;
}

export interface TaskMessage {
  id: string;
  taskId: string;
  senderId: string;
  senderName: string;
  senderRole: 'user' | 'assistant' | 'system' | 'executor';
  content: string;
  timestamp: string;
  rawMessageId?: string;
}

export interface TaskEvent {
  id: string;
  timestamp: string;
  type:
    | 'created'
    | 'dispatched'
    | 'tool_call'
    | 'approval_requested'
    | 'approved'
    | 'execution_finished'
    | 'delivery_attempt';
  summary: string;
  detail?: string;
}

export interface Task {
  id: string;
  title: string;
  originalGoal: string;
  ownerId: string;
  ownerName: string;
  source: 'qq_private' | 'qq_group' | 'web_admin' | 'api';
  sourceName: string;
  sourceGroupId?: string;
  executionStatus: TaskExecutionStatus;
  resultStatus: TaskResultStatus;
  deliveryStatus: TaskDeliveryStatus;
  assignedHarness: string;
  assignedModel: string;
  diagnostic?: { code: string; summary: string; action: string } | null;
  executionProfile?: { providerId: string; modelId: string; harnessId: string; profileVersion: number } | null;
  timing?: {
    source: 'runtime_observed' | 'ledger';
    runId: string | null;
    sharedRun: boolean;
    phase: string;
    receivedAt: string | null;
    executionStartedAt: string | null;
    requestAcceptedAt: string | null;
    firstOutputObservedAt: string | null;
    terminalObservedAt: string | null;
    replyDeliveredAt: string | null;
    queueMs: number | null;
    preparationMs: number | null;
    timeToFirstOutputMs: number | null;
    executionMs: number | null;
    deliveryMs: number | null;
    totalMs: number | null;
    runtimeSubmissionCount: number | null;
    retryAttempt?: number | null;
    nextRetryAt?: string | null;
    toolCallCount: number | null;
    modelCallCount: number | null;
    firstTokenMs: number | null;
    unknownReason: string | null;
  };
  createdAt: string;
  updatedAt: string;
  version: number;
  activeTurnId?: string;
  messages: TaskMessage[];
  attachments: TaskAttachment[];
  events: TaskEvent[];
  childTaskIds: string[];
  outputArtifacts: { name: string; type: string; summary: string }[];
  allowedActions: ('supplement' | 'continue' | 'stop' | 'approve' | 'reconcile')[];
  deliveryReceipt?: {
    messageId?: string;
    deliveredAt?: string;
    errorDetail?: string;
    unknownReason?: string;
  };
}

export interface TaskFilter {
  taskGroup?: 'active' | 'action_required' | 'all';
  query?: string;
  executionStatus?: TaskExecutionStatus | 'all';
  resultStatus?: TaskResultStatus | 'all';
  deliveryStatus?: TaskDeliveryStatus | 'all';
  owner?: string;
  source?: string;
}

export interface TaskList {
  items: Task[];
  hasMore: boolean;
  limit?: number;
}
