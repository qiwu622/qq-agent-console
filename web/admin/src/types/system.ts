export interface SystemDiagnosticEvent {
  id: string;
  timestamp: string;
  level: 'info' | 'warn' | 'error';
  component: string;
  message: string;
  taskId?: string;
  details?: string;
}

export interface AuditLog {
  id: string;
  timestamp: string;
  actor: string;
  role: string;
  action: string;
  targetResource: string;
  status: 'success' | 'rejected';
  ipAddress: string;
}

export interface SystemInfo {
  version: string;
  commitHash: string;
  buildTime: string;
  nodeEnvironment: string;
  backup: {
    lastBackupTime: string;
    backupSizeBytes: number;
    autoBackupEnabled: boolean;
    destination: string;
  };
  integrations: {
    qqGateway: 'connected' | 'disconnected' | 'degraded' | 'unknown';
    windowsBridge: 'connected' | 'disconnected' | 'unknown';
    remoteExecutors: 'connected' | 'disconnected';
  };
  permissions: {
    currentRole: 'admin' | 'viewer';
    canEditModels: boolean;
    canDeleteKnowledge: boolean;
    canRestartServices: false; // explicitly explain unimplemented in web UI!
  };
}
