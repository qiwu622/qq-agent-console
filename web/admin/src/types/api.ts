export type AppMode = 'demo' | 'live';

export interface ApiError {
  code: string;
  message: string;
  requestId?: string;
  retryAfterSeconds?: number;
  status?: number;
}

export interface ApiResponse<T> {
  data?: T;
  error?: ApiError;
}

export interface ListResponse<T> {
  items: T[];
  nextCursor: string | null;
  observedAt: string;
}

export type OperationStatus = 'pending' | 'confirmed' | 'rejected' | 'unknown';

export interface Operation {
  id: string;
  status: OperationStatus;
  message: string;
  resourceId?: string;
  createdAt: string;
  actionType: string;
}

export interface Bootstrap {
  instance: {
    id: string;
    name: string;
    version: string;
    environment: string;
    uptimeSeconds: number;
  };
  mode: AppMode;
  role: 'admin' | 'viewer';
  csrfToken?: string;
  capabilities: {
    canMutateTasks: boolean;
    canManageProviders: boolean;
    canManageProfiles: boolean;
    canManageKnowledge: boolean;
    canOperateBridge: boolean;
    canManageSystem: boolean;
  };
  observedAt: string;
}
