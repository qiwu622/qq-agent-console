import {
  Bootstrap,
  Operation,
  ApiError,
} from '../types/api';
import { OverviewData, ActionItem } from '../types/workbench';
import { Task, TaskFilter, TaskList } from '../types/task';
import { Conversation, ConversationMessage } from '../types/conversation';
import { DeviceState } from '../types/device';
import {
  Provider,
  HarnessDescriptor,
  ModelProfile,
  ModelValidation,
  BehaviorPolicy,
  ProviderDiscoverPayload,
  ProviderDiscoverResult,
} from '../types/model';
import { KnowledgeEntry, KnowledgeList, KnowledgeWrite, KnowledgeSaveReceipt } from '../types/knowledge';
import { ResourcePage, ResourceKind } from '../types/resource';
import { SystemInfo, SystemDiagnosticEvent, AuditLog, QQLoginState } from '../types/system';
import {
  MOCK_BOOTSTRAP,
  MOCK_OVERVIEW,
  MOCK_TASKS,
  MOCK_PROVIDERS,
  MOCK_MODELS,
  MOCK_HARNESSES,
  MOCK_PROFILES,
  MOCK_BEHAVIOR_POLICY,
  MOCK_CONVERSATIONS,
  MOCK_DEVICE_STATE,
  MOCK_KNOWLEDGE,
  MOCK_SYSTEM_INFO,
  MOCK_SYSTEM_DIAGNOSTICS,
  MOCK_AUDIT_LOGS,
} from '../mock/fixtures';

function taskInGroup(task: Task, group: TaskFilter['taskGroup']): boolean {
  if (group === 'active') return ['pending', 'running', 'waiting', 'blocked', 'recovering', 'delegated', 'pending_approval'].includes(task.executionStatus);
  if (group === 'action_required') return ['blocked', 'failed', 'pending_approval'].includes(task.executionStatus) ||
    (task.executionStatus === 'completed' && ['unknown', 'failed'].includes(task.deliveryStatus));
  return true;
}

export interface Transport {
  getResources(kind: ResourceKind, umo: string, query: string, offset: number): Promise<ResourcePage>;
  getBootstrap(): Promise<Bootstrap>;
  getOverview(): Promise<OverviewData>;
  getTasks(filter?: TaskFilter): Promise<Task[]>;
  getTaskList(filter?: TaskFilter): Promise<TaskList>;
  getTask(id: string): Promise<Task>;
  executeTaskAction(
    taskId: string,
    action: string,
    expectedVersion: number,
    payload?: { text?: string; turnId?: string; requestId?: string }
  ): Promise<Operation>;
  getOperation(id: string): Promise<Operation>;
  getConversations(): Promise<Conversation[]>;
  getConversation(id: string): Promise<{ conversation: Conversation; messages: ConversationMessage[] }>;
  stopConversationWatch(conversationId: string, expectedVersion?: number): Promise<Operation>;
  getDeviceState(): Promise<DeviceState>;
  renewKeepAwakeLease(minutes: number): Promise<Operation>;
  getProviders(): Promise<Provider[]>;
  getProviderSave(requestId: string): Promise<Provider>;
  discoverModels(
    payload: ProviderDiscoverPayload,
    abortSignal?: AbortSignal
  ): Promise<ProviderDiscoverResult>;
  saveProvider(provider: Partial<Provider> & { apiKey?: string; requestId?: string }): Promise<Provider>;
  updateProvider(
    id: string,
    expectedVersion: number,
    patch: Partial<Provider> & { apiKey?: string; requestId?: string }
  ): Promise<Provider>;
  getHarnesses(): Promise<HarnessDescriptor[]>;
  getProfiles(): Promise<ModelProfile[]>;
  startModelValidation(draft: Partial<ModelProfile>, requestId: string): Promise<ModelValidation>;
  getModelValidation(id: string): Promise<ModelValidation>;
  getModelValidationByRequest(requestId: string): Promise<ModelValidation>;
  getProfileHistory(id: string): Promise<ModelProfile[]>;
  restoreProfile(id: string, expectedVersion: number, historyVersion: number, requestId?: string): Promise<ModelProfile>;
  getProfileSave(requestId: string): Promise<ModelProfile>;
  publishProfile(id: string, expectedVersion: number): Promise<ModelProfile>;
  updateProfile(
    id: string,
    expectedVersion: number,
    patch: Partial<ModelProfile>,
    requestId?: string
  ): Promise<ModelProfile>;
  validateProfile(
    draft: Partial<ModelProfile>
  ): Promise<{ compatible: boolean; warnings: string[]; fieldErrors: Record<string, string> }>;
  getBehaviorPolicy(): Promise<BehaviorPolicy>;
  getKnowledgeList(query?: string, scope?: string, kind?: string): Promise<KnowledgeList>;
  mutateKnowledge(requestId: string, draft: KnowledgeWrite): Promise<KnowledgeSaveReceipt>;
  getKnowledgeSave(requestId: string): Promise<KnowledgeSaveReceipt>;
  createKnowledge(entry: Omit<KnowledgeEntry, 'id' | 'version' | 'updatedAt'>): Promise<KnowledgeEntry>;
  updateKnowledge(
    id: string,
    expectedVersion: number,
    draft: Partial<KnowledgeEntry>
  ): Promise<KnowledgeEntry>;
  deleteKnowledge(id: string, expectedVersion: number): Promise<{ id: string; success: boolean }>;
  getSystemInfo(): Promise<SystemInfo>;
  getQQLogin(): Promise<QQLoginState>;
  refreshQQLogin(): Promise<QQLoginState>;
  getDiagnosticEvents(): Promise<SystemDiagnosticEvent[]>;
  getAuditLogs(): Promise<AuditLog[]>;
}

/**
 * Mock Transport - Operates completely in-memory with persistent synthetic data for demo sessions
 */
export class MockTransport implements Transport {
  async getResources(kind: ResourceKind, _umo: string, _query: string, offset: number): Promise<ResourcePage> {
    return { kind, items: [], total: 0, offset, hasMore: false, scopes: [], summary: {memories:0,blocks:0,files:0,totalBytes:0,chatFailures:0,diskFreeBytes:null,maxFileBytes:104857600,minFreeBytes:1073741824} };
  }
  private profileSaves = new Map<string, { identity: string; profile: ModelProfile }>();
  async getProfileSave(requestId: string): Promise<ModelProfile> {
    const saved = this.profileSaves.get(requestId);
    if (!saved) throw { code: 'SAVE_UNKNOWN', status: 404, message: '尚未查到配置保存凭据' } as ApiError;
    return { ...saved.profile, currentProfileVersion: this.profiles.find(p => p.id === saved.profile.id)?.version };
  }
  private savedProfileRequest(requestId: string | undefined, identity: string): Promise<ModelProfile> | null {
    const saved = requestId ? this.profileSaves.get(requestId) : undefined;
    if (!saved) return null;
    if (saved.identity !== identity) throw { code: 'IDEMPOTENCY_CONFLICT', status: 409, message: '保存编号不能用于其他配置' } as ApiError;
    return this.getProfileSave(requestId!);
  }
  private providerSaves = new Map<string, Provider>();
  async getProviderSave(requestId: string): Promise<Provider> {
    const saved = this.providerSaves.get(requestId);
    if (!saved) throw { code: 'SAVE_UNKNOWN', status: 404, message: '尚未查到保存凭据' } as ApiError;
    return saved;
  }
  private tasks: Task[] = JSON.parse(JSON.stringify(MOCK_TASKS));
  private providers: Provider[] = JSON.parse(JSON.stringify(MOCK_PROVIDERS));
  private profiles: ModelProfile[] = JSON.parse(JSON.stringify(MOCK_PROFILES));
  private knowledge: KnowledgeEntry[] = JSON.parse(JSON.stringify(MOCK_KNOWLEDGE));
  private knowledgeSaves = new Map<string, { identity: string; result: Promise<KnowledgeSaveReceipt> }>();

  async getKnowledgeSave(requestId: string): Promise<KnowledgeSaveReceipt> {
    const saved = this.knowledgeSaves.get(requestId);
    if (!saved) throw { status: 404, code: 'SAVE_UNKNOWN', message: '尚未查到资料操作凭据' };
    const receipt = await saved.result;
    return { ...receipt, currentVersion: this.knowledge.find(item => item.id === receipt.id)?.version ?? null };
  }

  async mutateKnowledge(requestId: string, draft: KnowledgeWrite): Promise<KnowledgeSaveReceipt> {
    const identity = JSON.stringify(draft);
    const previous = this.knowledgeSaves.get(requestId);
    if (previous) {
      if (identity !== previous.identity) throw { status: 409, code: 'IDEMPOTENCY_CONFLICT', message: '同一操作编号不能用于不同资料请求' };
      return this.getKnowledgeSave(requestId);
    }
    const result = (async () => {
      const entry = draft.operation === 'create' ? await this.createKnowledge(draft.patch)
        : draft.operation === 'update' ? await this.updateKnowledge(draft.id, draft.expectedVersion, draft.patch) : null;
      if (draft.operation === 'delete') await this.deleteKnowledge(draft.id, draft.expectedVersion);
      return { requestId, operation: draft.operation, id: entry?.id ?? (draft as Extract<KnowledgeWrite, { operation: 'delete' }>).id,
        version: entry?.version ?? (draft as Extract<KnowledgeWrite, { operation: 'delete' }>).expectedVersion,
        deleted: draft.operation === 'delete', entry: entry ? JSON.parse(JSON.stringify(entry)) : null,
        currentVersion: entry?.version ?? null };
    })();
    this.knowledgeSaves.set(requestId, { identity, result });
    try { return await result; } catch (error) { this.knowledgeSaves.delete(requestId); throw error; }
  }
  private conversations: Conversation[] = JSON.parse(JSON.stringify(MOCK_CONVERSATIONS));
  private deviceState: DeviceState = JSON.parse(JSON.stringify(MOCK_DEVICE_STATE));
  private operations: Map<string, Operation> = new Map();
  private validations: Map<string, ModelValidation> = new Map();
  private profileHistory: Map<string, ModelProfile[]> = new Map();

  async startModelValidation(_draft: Partial<ModelProfile>, requestId: string): Promise<ModelValidation> {
    const result: ModelValidation = {
      id: requestId, status: 'passed', level: 'provider_endpoint', executorStatus: 'not_verified',
      checks: (['text', 'tools', 'images'] as const).map(capability => ({ capability, status: 'passed', durationMs: 600, message: '演示验证结果；未向模型接口发送请求' })),
      observedAt: new Date().toISOString(), completedAt: new Date().toISOString(), totalDurationMs: 1800,
    };
    this.validations.set(result.id, result);
    return result;
  }
  async getModelValidation(id: string): Promise<ModelValidation> {
    const result = this.validations.get(id);
    if (!result) throw new Error('未找到接口验证记录');
    return result;
  }
  async getModelValidationByRequest(requestId: string): Promise<ModelValidation> {
    const result = this.validations.get(requestId);
    if (!result) throw { code: 'VALIDATION_UNKNOWN', status: 404, message: '尚未查到验证提交凭据' } as ApiError;
    return result;
  }
  async getProfileHistory(id: string): Promise<ModelProfile[]> { return [...(this.profileHistory.get(id) || [])].reverse(); }
  async restoreProfile(id: string, expectedVersion: number, historyVersion: number, requestId?: string): Promise<ModelProfile> {
    const identity = JSON.stringify(['restore', id, expectedVersion, historyVersion]);
    const prior = this.savedProfileRequest(requestId, identity);
    if (prior) return prior;
    const entry = this.profileHistory.get(id)?.find(profile => profile.version === historyVersion);
    if (!entry) throw new Error('未找到历史配置');
    const { providerId, modelId, harnessId, enableReasoning, reasoningEffort } = entry;
    const result = await this.updateProfile(id, expectedVersion, { providerId, modelId, harnessId, enableReasoning, reasoningEffort, restoredFromVersion: historyVersion });
    if (requestId) this.profileSaves.set(requestId, { identity, profile: { ...result } });
    return result;
  }

  async getQQLogin(): Promise<QQLoginState> {
    return { configured: true, isLogin: true, isOffline: false, accountMatches: true, expectedAccount: '演示账号', observedAt: new Date().toISOString() };
  }

  async refreshQQLogin(): Promise<QQLoginState> { return this.getQQLogin(); }

  async getBootstrap(): Promise<Bootstrap> {
    return { ...MOCK_BOOTSTRAP, mode: 'demo' };
  }

  async getOverview(): Promise<OverviewData> {
    const activeTasks = this.tasks.filter(task => taskInGroup(task, 'active'));
    const actionItems: ActionItem[] = this.tasks.filter(task => taskInGroup(task, 'action_required')).map(task =>
      MOCK_OVERVIEW.actionItems.find(item => item.taskId === task.id) || {
        id: task.id, taskId: task.id, title: task.title, type: task.deliveryStatus === 'failed' ? 'delivery_failed' : 'stale_worker',
        description: '请核对任务进度与发送回执。', severity: 'medium', createdAt: task.updatedAt, actionLabel: '查看任务', actionType: 'view_task',
      });
    return {
      ...MOCK_OVERVIEW,
      counts: { ...MOCK_OVERVIEW.counts, activeTasks: activeTasks.length, actionRequired: actionItems.length },
      activeTasks, actionItems, actionItemsTotal: actionItems.length,
      observedAt: new Date().toISOString(),
    };
  }

  async getTasks(filter?: TaskFilter): Promise<Task[]> {
    let result = [...this.tasks];
    if (!filter) return result;
    result = result.filter(task => taskInGroup(task, filter.taskGroup));

    if (filter.query) {
      const q = filter.query.toLowerCase();
      result = result.filter(
        (t) =>
          t.id.toLowerCase().includes(q) ||
          t.title.toLowerCase().includes(q) ||
          t.ownerName.toLowerCase().includes(q)
      );
    }
    if (filter.executionStatus && filter.executionStatus !== 'all') {
      result = result.filter((t) => t.executionStatus === filter.executionStatus);
    }
    if (filter.resultStatus && filter.resultStatus !== 'all') {
      result = result.filter((t) => t.resultStatus === filter.resultStatus);
    }
    if (filter.deliveryStatus && filter.deliveryStatus !== 'all') {
      result = result.filter((t) => t.deliveryStatus === filter.deliveryStatus);
    }
    return result;
  }

  async getTaskList(filter?: TaskFilter): Promise<TaskList> {
    return { items: await this.getTasks(filter), hasMore: false };
  }

  async getTask(id: string): Promise<Task> {
    const found = this.tasks.find((t) => t.id === id);
    if (!found) {
      throw {
        code: 'TASK_NOT_FOUND',
        message: `未找到 ID 为 ${id} 的任务`,
        status: 404,
      } as ApiError;
    }
    return found;
  }

  async executeTaskAction(
    taskId: string,
    action: string,
    expectedVersion: number,
    payload?: { text?: string; turnId?: string; requestId?: string }
  ): Promise<Operation> {
    const task = await this.getTask(taskId);
    if (task.version !== expectedVersion) {
      throw {
        code: 'VERSION_CONFLICT',
        message: `任务版本不一致 (预期: v${expectedVersion}, 实际: v${task.version})，请刷新后重试`,
        status: 409,
      } as ApiError;
    }

    const opId = payload?.requestId || `op-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    const op: Operation = {
      id: opId,
      status: 'pending',
      actionType: action,
      message: `操作请求已受理 [${action}]，等待执行器确认...`,
      resourceId: taskId,
      createdAt: new Date().toISOString(),
    };
    this.operations.set(opId, op);

    // Simulate async confirmation in demo memory
    setTimeout(() => {
      const liveTask = this.tasks.find((t) => t.id === taskId);
      if (liveTask) {
        liveTask.version += 1;
        if (action === 'stop') {
          liveTask.executionStatus = 'stopped';
          liveTask.events.push({
            id: `evt-${Date.now()}`,
            timestamp: new Date().toISOString(),
            type: 'execution_finished',
            summary: '操作已生效：任务已被管理员手动终止',
          });
        } else if (action === 'approve') {
          liveTask.executionStatus = 'running';
          liveTask.events.push({
            id: `evt-${Date.now()}`,
            timestamp: new Date().toISOString(),
            type: 'approved',
            summary: '人工审批通过，已恢复执行',
          });
        } else if (action === 'supplement') {
          liveTask.messages.push({
            id: `msg-${Date.now()}`,
            taskId: taskId,
            senderId: 'admin',
            senderName: '管理员',
            senderRole: 'user',
            content: payload?.text || '管理员补充说明已发送',
            timestamp: new Date().toISOString(),
          });
        }
      }
      this.operations.set(opId, {
        ...op,
        status: 'confirmed',
        message: `操作已确认生效 [${action}]`,
      });
    }, 600);

    return op;
  }

  async getOperation(id: string): Promise<Operation> {
    const op = this.operations.get(id);
    if (!op) {
      return {
        id,
        status: 'unknown',
        message: '未查询到操作状态或已超时失效',
        createdAt: new Date().toISOString(),
        actionType: 'unknown',
      };
    }
    return op;
  }

  async getConversations(): Promise<Conversation[]> {
    return this.conversations;
  }

  async getConversation(id: string): Promise<{ conversation: Conversation; messages: ConversationMessage[] }> {
    const conv = this.conversations.find((c) => c.id === id);
    if (!conv) {
      throw {
        code: 'CONVERSATION_NOT_FOUND',
        message: `未找到会话 ${id}`,
        status: 404,
      } as ApiError;
    }

    const messages: ConversationMessage[] = [
      {
        id: `cmsg-01`,
        conversationId: id,
        senderId: conv.targetId,
        senderName: conv.lastSenderName,
        isBot: false,
        isNotice: false,
        content: '你好，我们需要确认刚才的任务进展，请问排查完成了没有？',
        timestamp: '2026-09-20T09:20:00.000Z',
        associatedTaskId: conv.activeTaskId,
      },
      {
        id: `cmsg-notice-01`,
        conversationId: id,
        senderId: 'system',
        senderName: '系统通知',
        isBot: true,
        isNotice: true,
        noticeText: '检测到用户正在输入... (状态通知，非任务消息)',
        content: '',
        timestamp: '2026-09-20T09:20:05.000Z',
      },
      {
        id: `cmsg-02`,
        conversationId: id,
        senderId: 'qq-bot',
        senderName: 'QQ Agent (Bot)',
        isBot: true,
        isNotice: false,
        content: `已指派 Harness 执行并完成补丁生成，关联任务编号为 ${conv.activeTaskId || '无'}。`,
        timestamp: '2026-09-20T09:26:00.000Z',
        associatedTaskId: conv.activeTaskId,
      },
    ];

    return { conversation: conv, messages };
  }

  async stopConversationWatch(conversationId: string, expectedVersion?: number): Promise<Operation> {
    const conv = this.conversations.find((c) => c.id === conversationId);
    if (conv && conv.supplementWatch) {
      if (expectedVersion && expectedVersion < 0) {
        // validate non-negative version constraint
      }
      conv.supplementWatch.active = false;
      conv.supplementWatch.remainingSeconds = 0;
    }
    const op: Operation = {
      id: `op-watch-stop-${Date.now()}`,
      status: 'confirmed',
      actionType: 'stop_watch',
      message: '已结束当前会话的追问观察窗口',
      resourceId: conversationId,
      createdAt: new Date().toISOString(),
    };
    return op;
  }

  async getDeviceState(): Promise<DeviceState> {
    return this.deviceState;
  }

  async renewKeepAwakeLease(minutes: number): Promise<Operation> {
    this.deviceState.keepAwakeLease.active = true;
    this.deviceState.keepAwakeLease.remainingMinutes += minutes;
    return {
      id: `op-lease-${Date.now()}`,
      status: 'confirmed',
      actionType: 'renew_keep_awake',
      message: `已成功续订防休眠租约 +${minutes} 分钟`,
      createdAt: new Date().toISOString(),
    };
  }

  async getProviders(): Promise<Provider[]> {
    return this.providers;
  }

  async discoverModels(
    payload: ProviderDiscoverPayload,
    abortSignal?: AbortSignal
  ): Promise<ProviderDiscoverResult> {
    if (abortSignal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }

    // Typed error simulation for testing UI error states in demo
    const url = payload.baseUrl.toLowerCase();
    const label = payload.label.toLowerCase();

    if (url.includes('error-401') || label.includes('401')) {
      throw {
        code: 'INVALID_CREDENTIALS',
        message: '上游认证失败：API Key 无效或未授权该网关协议 (HTTP 401 Unauthorized)',
        status: 401,
        requestId: `req-err-401-${Date.now()}`,
      } as ApiError;
    }
    if (url.includes('error-429') || label.includes('429')) {
      throw {
        code: 'RATE_LIMIT_EXCEEDED',
        message: '上游模型服务请求频次超限，请稍后重试 (HTTP 429 Too Many Requests)',
        status: 429,
        retryAfterSeconds: 30,
        requestId: `req-err-429-${Date.now()}`,
      } as ApiError;
    }
    if (url.includes('error-timeout') || label.includes('timeout')) {
      throw {
        code: 'GATEWAY_TIMEOUT',
        message: '连接上游服务超时（超过 15000ms），请核对网络或代理设置',
        status: 504,
        requestId: `req-err-timeout-${Date.now()}`,
      } as ApiError;
    }
    if (url.includes('empty') || label.includes('empty')) {
      return {
        models: [],
        observedAt: new Date().toISOString(),
        source: 'mock',
        serverNotice: '服务商未返回任何可用模型列表。请切换手动输入模型 ID。',
      };
    }
    if (payload.protocol === 'custom') {
      return {
        models: [],
        observedAt: new Date().toISOString(),
        source: 'mock',
        serverNotice: '自定义网关协议 (Custom Adapter) 不支持自动探活发现，请在下方直接手动指定模型 ID。',
      };
    }

    // Return normalized mock models matching protocol
    let matchedModels = MOCK_MODELS.filter((m) => {
      if (payload.protocol === 'anthropic') return m.providerId.includes('anthropic');
      if (payload.protocol === 'google_gemini') return m.providerId.includes('gemini');
      return m.providerId.includes('open-router');
    });

    if (matchedModels.length === 0) {
      matchedModels = MOCK_MODELS.slice(0, 3);
    }

    return {
      models: matchedModels,
      observedAt: new Date().toISOString(),
      source: 'mock',
      serverNotice: '模拟模型列表（Demo 模式仿真返回）',
    };
  }

  async saveProvider(providerDraft: Partial<Provider> & { apiKey?: string; requestId?: string }): Promise<Provider> {
    const newId = `provider-${Date.now()}`;
    const newProvider: Provider = {
      id: newId,
      label: providerDraft.label || '新建服务商',
      protocol: providerDraft.protocol || 'openai_compatible',
      baseUrl: providerDraft.baseUrl || 'https://api.gateway.invalid/v1',
      websiteUrl: providerDraft.websiteUrl || '',
      credentialRef: `cred-vault://providers/${newId}-ref`,
      credentialStatus: providerDraft.apiKey ? 'valid' : 'untested',
      discoveredModelsCount: 0,
      isDefault: false,
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      version: 1,
    };
    this.providers.push(newProvider);
    if (providerDraft.requestId) this.providerSaves.set(providerDraft.requestId, newProvider);
    return newProvider;
  }

  async updateProvider(
    id: string,
    expectedVersion: number,
    patch: Partial<Provider> & { apiKey?: string; requestId?: string }
  ): Promise<Provider> {
    const idx = this.providers.findIndex((p) => p.id === id);
    if (idx === -1) {
      throw {
        code: 'PROVIDER_NOT_FOUND',
        message: `未找到服务商 ${id}`,
        status: 404,
      } as ApiError;
    }
    const current = this.providers[idx];
    if (current.version !== expectedVersion) {
      throw {
        code: 'VERSION_CONFLICT',
        message: '服务商配置已被其他操作修改，请刷新后重试',
        status: 409,
      } as ApiError;
    }

    const updated: Provider = {
      ...current,
      label: patch.label ?? current.label,
      baseUrl: patch.baseUrl ?? current.baseUrl,
      websiteUrl: patch.websiteUrl ?? current.websiteUrl,
      protocol: patch.protocol ?? current.protocol,
      credentialStatus: patch.apiKey ? 'valid' : current.credentialStatus,
      updatedAt: new Date().toISOString(),
      version: current.version + 1,
    };
    this.providers[idx] = updated;
    if (patch.requestId) this.providerSaves.set(patch.requestId, updated);
    return updated;
  }

  async getHarnesses(): Promise<HarnessDescriptor[]> {
    return MOCK_HARNESSES;
  }

  async getProfiles(): Promise<ModelProfile[]> {
    return this.profiles;
  }

  async publishProfile(id: string, expectedVersion: number): Promise<ModelProfile> {
    const profile = this.profiles.find(p => p.id === id);
    if (!profile || profile.version !== expectedVersion) throw { code: 'VERSION_CONFLICT', message: '配置版本已变更，请刷新后核对', status: 409 } as ApiError;
    const result: ModelProfile = { ...profile, publicationStatus: 'published', publishedVersion: profile.version, publicationMessage: null, applicationStatus: 'future_only' };
    this.profiles = this.profiles.map(p => p.id === id ? result : p);
    return result;
  }

  async updateProfile(
    id: string,
    expectedVersion: number,
    patch: Partial<ModelProfile>,
    requestId?: string
  ): Promise<ModelProfile> {
    const identity = JSON.stringify(['save', id, expectedVersion, patch]);
    const prior = this.savedProfileRequest(requestId, identity);
    if (prior) return prior;
    const idx = this.profiles.findIndex((p) => p.id === id);
    if (idx === -1) {
      throw {
        code: 'PROFILE_NOT_FOUND',
        message: `未找到模型配置 ${id}`,
        status: 404,
      } as ApiError;
    }
    const current = this.profiles[idx];
    if (current.version !== expectedVersion) {
      throw {
        code: 'VERSION_CONFLICT',
        message: '模型配置版本冲突',
        status: 409,
      } as ApiError;
    }

    // Important: Distinct default vs effective runtime session (Review point 3)
    this.profileHistory.set(id, [...(this.profileHistory.get(id) || []), { ...current }]);
    const isChangingDefault = patch.harnessId !== current.effectiveSessionHarnessId || patch.modelId !== current.effectiveSessionModelId;
    
    const updated: ModelProfile = {
      ...current,
      ...patch,
      version: current.version + 1,
      updatedAt: new Date().toISOString(),
      // Configured default updated, but existing active sessions remain on their effective harness
      effectiveSessionHarnessId: current.effectiveSessionHarnessId,
      effectiveSessionModelId: current.effectiveSessionModelId,
      applicationStatus: isChangingDefault ? 'future_only' : current.applicationStatus,
    };
    this.profiles[idx] = updated;
    if (requestId) this.profileSaves.set(requestId, { identity, profile: { ...updated } });
    return updated;
  }

  async validateProfile(
    draft: Partial<ModelProfile>
  ): Promise<{ compatible: boolean; warnings: string[]; fieldErrors: Record<string, string> }> {
    const fieldErrors: Record<string, string> = {};
    const warnings: string[] = [];

    if (!draft.providerId) fieldErrors.providerId = '必须指定服务商';
    if (!draft.modelId) fieldErrors.modelId = '必须指定模型 ID';
    if (!draft.harnessId) fieldErrors.harnessId = '必须选择 Harness';

    const harness = MOCK_HARNESSES.find((h) => h.id === draft.harnessId);
    if (harness) {
      if (harness.availability !== 'ready') {
        fieldErrors.harnessId = `${harness.name} 尚未接入或未就绪（${harness.availability}），禁止配置为主策略`;
      }

      const provider = this.providers.find((p) => p.id === draft.providerId);
      if (provider && !harness.acceptedProtocols.includes(provider.protocol)) {
        fieldErrors.harnessId = `执行器 ${harness.name} 仅支持协议 [${harness.acceptedProtocols.join(', ')}]，而所选服务商使用协议 [${provider.protocol}]，两者不兼容`;
      }
    }

    return {
      compatible: Object.keys(fieldErrors).length === 0,
      warnings,
      fieldErrors,
    };
  }

  async getBehaviorPolicy(): Promise<BehaviorPolicy> {
    return MOCK_BEHAVIOR_POLICY;
  }

  async getKnowledgeList(query?: string, scope?: string, kind?: string): Promise<KnowledgeList> {
    let result = [...this.knowledge];
    if (query) {
      const q = query.toLowerCase();
      result = result.filter(
        (k) =>
          k.id.toLowerCase().includes(q) || k.title.toLowerCase().includes(q) ||
          k.content.toLowerCase().includes(q) ||
          k.tags.some((t) => t.toLowerCase().includes(q))
      );
    }
    if (scope && scope !== 'all') {
      result = result.filter((k) => k.scope === scope);
    }
    if (kind && kind !== 'all') {
      result = result.filter((k) => k.kind === kind);
    }
    return { items: result.slice(0, 500), total: result.length, limit: 500, hasMore: result.length > 500 };
  }

  async createKnowledge(
    entry: Omit<KnowledgeEntry, 'id' | 'version' | 'updatedAt'>
  ): Promise<KnowledgeEntry> {
    const newEntry: KnowledgeEntry = {
      id: `know-${Date.now()}`,
      version: 1,
      updatedAt: new Date().toISOString(),
      ...entry,
    };
    this.knowledge.unshift(newEntry);
    return newEntry;
  }

  async updateKnowledge(
    id: string,
    expectedVersion: number,
    draft: Partial<KnowledgeEntry>
  ): Promise<KnowledgeEntry> {
    const idx = this.knowledge.findIndex((k) => k.id === id);
    if (idx === -1) {
      throw {
        code: 'KNOWLEDGE_NOT_FOUND',
        message: `未找到知识条目 ${id}`,
        status: 404,
      } as ApiError;
    }
    const current = this.knowledge[idx];
    if (current.version !== expectedVersion) {
      throw {
        code: 'VERSION_CONFLICT',
        message: `版本并发冲突：当前版本为 v${current.version}，预期版本为 v${expectedVersion}。请刷新后重新编辑。`,
        status: 409,
      } as ApiError;
    }

    const updated: KnowledgeEntry = {
      ...current,
      ...draft,
      version: current.version + 1,
      updatedAt: new Date().toISOString(),
    };
    this.knowledge[idx] = updated;
    return updated;
  }

  async deleteKnowledge(id: string, expectedVersion: number): Promise<{ id: string; success: boolean }> {
    const idx = this.knowledge.findIndex((k) => k.id === id);
    if (idx === -1) {
      throw {
        code: 'KNOWLEDGE_NOT_FOUND',
        message: `知识条目 ${id} 已不存在`,
        status: 404,
      } as ApiError;
    }
    if (this.knowledge[idx].version !== expectedVersion) {
      throw {
        code: 'VERSION_CONFLICT',
        message: '删除前置校验失败：版本不一致',
        status: 409,
      } as ApiError;
    }

    this.knowledge.splice(idx, 1);
    return { id, success: true };
  }

  async getSystemInfo(): Promise<SystemInfo> {
    return MOCK_SYSTEM_INFO;
  }

  async getDiagnosticEvents(): Promise<SystemDiagnosticEvent[]> {
    return MOCK_SYSTEM_DIAGNOSTICS;
  }

  async getAuditLogs(): Promise<AuditLog[]> {
    return MOCK_AUDIT_LOGS;
  }
}

/**
 * Http Transport - Strictly targets `/admin/api/v1/...`
 * Invariant: Failure NEVER falls back to demo fixtures or fakes success!
 */
export class HttpTransport implements Transport {
  async getResources(kind: ResourceKind, umo: string, query: string, offset: number): Promise<ResourcePage> {
    return this.request('/resources?' + new URLSearchParams({kind,umo,query,offset:String(offset)}));
  }
  private baseUrl = '/admin/api/v1';
  private csrfToken: string | null = null;

  async getProviderSave(requestId: string): Promise<Provider> {
    return this.request(`/provider-saves/${encodeURIComponent(requestId)}`);
  }

  async startModelValidation(draft: Partial<ModelProfile>, requestId: string): Promise<ModelValidation> {
    return this.request('/model-validations', { method: 'POST', body: JSON.stringify({ ...draft, requestId }) });
  }
  async getModelValidation(id: string): Promise<ModelValidation> { return this.request(`/model-validations/${encodeURIComponent(id)}`); }
  async getModelValidationByRequest(requestId: string): Promise<ModelValidation> { return this.request(`/model-validations/by-request/${encodeURIComponent(requestId)}`); }
  async getProfileHistory(id: string): Promise<ModelProfile[]> {
    const result = await this.request<{ items: ModelProfile[] }>(`/profiles/${encodeURIComponent(id)}/history`);
    return result.items;
  }
  async restoreProfile(id: string, expectedVersion: number, historyVersion: number, requestId?: string): Promise<ModelProfile> {
    return this.request(`/profiles/${encodeURIComponent(id)}/restore`, { method: 'POST', body: JSON.stringify({ expectedVersion, historyVersion, requestId }) }, requestId ? 30000 : undefined);
  }
  async getProfileSave(requestId: string): Promise<ModelProfile> {
    return this.request(`/profile-saves/${encodeURIComponent(requestId)}`);
  }

  async getQQLogin(): Promise<QQLoginState> { return this.request('/qq/login'); }
  async refreshQQLogin(): Promise<QQLoginState> { return this.request('/qq/login/refresh', { method: 'POST', body: '{}' }); }

  private async request<T>(
    path: string,
    options: RequestInit = {},
    recoverableWriteTimeout?: number
  ): Promise<T> {
    const headers = new Headers(options.headers || {});
    headers.set('Accept', 'application/json');
    if (this.csrfToken && options.method && options.method !== 'GET') {
      headers.set('X-CSRF-Token', this.csrfToken);
    }
    if (options.body && typeof options.body === 'string' && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json');
    }

    // Only writes with a durable save ID opt in. A write timeout is unknown,
    // and its caller must reconcile the receipt instead of blindly retrying.
    const isRead = (options.method || 'GET').toUpperCase() === 'GET';
    const readController = isRead || recoverableWriteTimeout ? new AbortController() : null;
    let readTimedOut = false;
    const abortRead = () => readController?.abort();
    if (readController && options.signal) {
      if (options.signal.aborted) abortRead();
      else options.signal.addEventListener('abort', abortRead, { once: true });
    }
    const deadline = readController ? setTimeout(() => {
      readTimedOut = true;
      readController.abort();
    }, recoverableWriteTimeout || 30000) : undefined;

    try {
      let response: Response;
      try {
        response = await fetch(`${this.baseUrl}${path}`, {
          ...options,
          signal: readController?.signal ?? options.signal,
          headers,
          credentials: 'same-origin',
        });
      } catch (err: any) {
        if (err.name === 'AbortError') {
          throw err;
        }
        throw {
          code: 'BACKEND_UNAVAILABLE',
          message: `后端服务无法连接 (${this.baseUrl}${path})。Live 模式严格禁止静默回退到 Mock 演示数据。请确认生产后端服务已启动。`,
          status: 503,
        } as ApiError;
      }

      if (!response.ok) {
        let errorData: any = {};
        try {
          errorData = await response.json();
        } catch {
          // non-json response
        }
        if (response.status === 401 && errorData.error?.code === 'AUTH_REQUIRED' && path !== '/bootstrap') {
          this.csrfToken = null;
          window.dispatchEvent(new Event('qq-auth-expired'));
        }

        throw {
          code: errorData.error?.code || `HTTP_${response.status}`,
          message:
            errorData.error?.message ||
            `后端请求失败：HTTP ${response.status} ${response.statusText}`,
          status: response.status,
          requestId: errorData.error?.requestId,
          retryAfterSeconds: errorData.error?.retryAfterSeconds,
        } as ApiError;
      }

      const payload = await response.json();
      return payload as T;
    } catch (err) {
      if (readTimedOut) throw { code: isRead ? 'READ_TIMEOUT' : 'SAVE_RESPONSE_TIMEOUT', message: isRead ? '读取后端数据超时，请稍后刷新。' : '配置保存响应超时，保存结果尚未确认。', status: 408 } as ApiError;
      throw err;
    } finally {
      clearTimeout(deadline);
      options.signal?.removeEventListener('abort', abortRead);
    }
  }

  async login(username: string, password: string, code: string): Promise<void> {
    await this.request('/auth/login', { method: 'POST', body: JSON.stringify({ username, password, code }) });
  }

  async logout(): Promise<void> {
    await this.request('/auth/logout', { method: 'POST', body: '{}' });
    this.csrfToken = null;
  }

  async getBootstrap(): Promise<Bootstrap> {
    const data = await this.request<Bootstrap>('/bootstrap');
    if (data.csrfToken) {
      this.csrfToken = data.csrfToken;
    }
    return data;
  }

  async getOverview(): Promise<OverviewData> {
    return this.request<OverviewData>('/overview');
  }

  async getTasks(filter?: TaskFilter): Promise<Task[]> {
    return (await this.getTaskList(filter)).items;
  }

  async getTaskList(filter?: TaskFilter): Promise<TaskList> {
    const params = new URLSearchParams();
    if (filter?.taskGroup) params.set('taskGroup', filter.taskGroup);
    if (filter?.query) params.set('query', filter.query);
    if (filter?.executionStatus) params.set('executionStatus', filter.executionStatus);
    if (filter?.resultStatus) params.set('resultStatus', filter.resultStatus);
    if (filter?.deliveryStatus) params.set('deliveryStatus', filter.deliveryStatus);
    const queryStr = params.toString() ? `?${params.toString()}` : '';
    const res = await this.request<TaskList>(`/tasks${queryStr}`);
    return { items: res.items || [], hasMore: res.hasMore === true, limit: res.limit };
  }

  async getTask(id: string): Promise<Task> {
    return this.request<Task>(`/tasks/${id}`);
  }

  async executeTaskAction(
    taskId: string,
    action: string,
    expectedVersion: number,
    payload?: { text?: string; turnId?: string; requestId?: string }
  ): Promise<Operation> {
    const reqId = payload?.requestId || `req-action-${Date.now()}`;
    return this.request<Operation>(`/tasks/${taskId}/actions`, {
      method: 'POST',
      body: JSON.stringify({
        action,
        expectedVersion,
        requestId: reqId,
        text: payload?.text,
        turnId: payload?.turnId,
      }),
    });
  }

  async getOperation(id: string): Promise<Operation> {
    return this.request<Operation>(`/operations/${id}`);
  }

  async getConversations(): Promise<Conversation[]> {
    const res = await this.request<{ items: Conversation[] }>('/conversations');
    return res.items || [];
  }

  async getConversation(id: string): Promise<{ conversation: Conversation; messages: ConversationMessage[] }> {
    return this.request<{ conversation: Conversation; messages: ConversationMessage[] }>(
      `/conversations/${id}`
    );
  }

  async stopConversationWatch(conversationId: string, expectedVersion?: number): Promise<Operation> {
    return this.request<Operation>(`/watches/${conversationId}/stop`, {
      method: 'POST',
      body: JSON.stringify({
        requestId: `req-watch-${Date.now()}`,
        expectedVersion,
      }),
    });
  }

  async getDeviceState(): Promise<DeviceState> {
    return this.request<DeviceState>('/devices');
  }

  async renewKeepAwakeLease(minutes: number): Promise<Operation> {
    return this.request<Operation>('/devices/keep-awake/renew', {
      method: 'POST',
      body: JSON.stringify({ minutes, requestId: `req-lease-${Date.now()}` }),
    });
  }

  async getProviders(): Promise<Provider[]> {
    const res = await this.request<{ items: Provider[] }>('/providers');
    return res.items || [];
  }

  async discoverModels(
    payload: ProviderDiscoverPayload,
    abortSignal?: AbortSignal
  ): Promise<ProviderDiscoverResult> {
    return this.request<ProviderDiscoverResult>('/providers/discover', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal: abortSignal,
    });
  }

  async saveProvider(provider: Partial<Provider> & { apiKey?: string; requestId?: string }): Promise<Provider> {
    return this.request<Provider>('/providers', {
      method: 'POST',
      body: JSON.stringify(provider),
    });
  }

  async updateProvider(
    id: string,
    expectedVersion: number,
    patch: Partial<Provider> & { apiKey?: string; requestId?: string }
  ): Promise<Provider> {
    return this.request<Provider>(`/providers/${id}`, {
      method: 'PUT',
      body: JSON.stringify({ expectedVersion, ...patch }),
    });
  }

  async getHarnesses(): Promise<HarnessDescriptor[]> {
    const res = await this.request<{ items: HarnessDescriptor[] }>('/harnesses');
    return res.items || [];
  }

  async getProfiles(): Promise<ModelProfile[]> {
    const res = await this.request<{ items: ModelProfile[] }>('/profiles');
    return res.items || [];
  }

  async publishProfile(id: string, expectedVersion: number): Promise<ModelProfile> {
    return this.request<ModelProfile>(`/profiles/${id}/publish`, { method: 'POST', body: JSON.stringify({ expectedVersion }) });
  }

  async updateProfile(
    id: string,
    expectedVersion: number,
    patch: Partial<ModelProfile>,
    requestId?: string
  ): Promise<ModelProfile> {
    return this.request<ModelProfile>(`/profiles/${encodeURIComponent(id)}`, {
      method: 'PUT',
      body: JSON.stringify({ ...patch, expectedVersion, requestId }),
    }, requestId ? 30000 : undefined);
  }

  async validateProfile(
    draft: Partial<ModelProfile>
  ): Promise<{ compatible: boolean; warnings: string[]; fieldErrors: Record<string, string> }> {
    return this.request<{ compatible: boolean; warnings: string[]; fieldErrors: Record<string, string> }>(
      '/profiles/validate',
      {
        method: 'POST',
        body: JSON.stringify(draft),
      }
    );
  }

  async getBehaviorPolicy(): Promise<BehaviorPolicy> {
    return this.request<BehaviorPolicy>('/behavior/policy');
  }

  async getKnowledgeSave(requestId: string): Promise<KnowledgeSaveReceipt> {
    return this.request<KnowledgeSaveReceipt>(`/knowledge-saves/${encodeURIComponent(requestId)}`);
  }

  async mutateKnowledge(requestId: string, draft: KnowledgeWrite): Promise<KnowledgeSaveReceipt> {
    const path = draft.operation === 'create' ? '/knowledge' : `/knowledge/${encodeURIComponent(draft.id)}`;
    const body = draft.operation === 'create' ? { ...draft.patch, requestId }
      : { ...(draft.operation === 'update' ? draft.patch : {}), expectedVersion: draft.expectedVersion, requestId };
    return this.request<KnowledgeSaveReceipt>(path, {
      method: { create: 'POST', update: 'PUT', delete: 'DELETE' }[draft.operation], body: JSON.stringify(body),
    }, 30000);
  }

  async getKnowledgeList(query?: string, scope?: string, kind?: string): Promise<KnowledgeList> {
    const params = new URLSearchParams();
    if (query) params.set('query', query);
    if (scope) params.set('scope', scope);
    if (kind) params.set('kind', kind);
    const queryStr = params.toString() ? `?${params.toString()}` : '';
    const res = await this.request<KnowledgeList>(`/knowledge${queryStr}`);
    return { items: res.items || [], total: res.total, limit: res.limit || 500, hasMore: res.hasMore === true };
  }

  async createKnowledge(
    entry: Omit<KnowledgeEntry, 'id' | 'version' | 'updatedAt'>
  ): Promise<KnowledgeEntry> {
    return this.request<KnowledgeEntry>('/knowledge', {
      method: 'POST',
      body: JSON.stringify(entry),
    });
  }

  async updateKnowledge(
    id: string,
    expectedVersion: number,
    draft: Partial<KnowledgeEntry>
  ): Promise<KnowledgeEntry> {
    return this.request<KnowledgeEntry>(`/knowledge/${id}`, {
      method: 'PUT',
      body: JSON.stringify({ expectedVersion, ...draft }),
    });
  }

  async deleteKnowledge(id: string, expectedVersion: number): Promise<{ id: string; success: boolean }> {
    return this.request<{ id: string; success: boolean }>(`/knowledge/${id}`, {
      method: 'DELETE',
      body: JSON.stringify({ expectedVersion }),
    });
  }

  async getSystemInfo(): Promise<SystemInfo> {
    return this.request<SystemInfo>('/system');
  }

  async getDiagnosticEvents(): Promise<SystemDiagnosticEvent[]> {
    const res = await this.request<{ items: SystemDiagnosticEvent[] }>('/system/diagnostics');
    return res.items || [];
  }

  async getAuditLogs(): Promise<AuditLog[]> {
    const res = await this.request<{ items: AuditLog[] }>('/system/audit-logs');
    return res.items || [];
  }
}
