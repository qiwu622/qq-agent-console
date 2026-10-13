export interface ExecutorNode {
  id: string;
  name: string;
  category: 'server_admin' | 'public_slot' | 'windows_bridge';
  status: 'healthy' | 'warning' | 'stale' | 'offline' | 'unknown';
  lastSampleTime: string;
  ipAddress: string;
  hostname: string;
  activeSessions: number;
  maxConcurrency: number;
  capabilities: string[];
  currentProject?: string;
  osInfo: string;
  version: string;
}

export interface MonitorKeepAwakeLease {
  known?: boolean;
  active: boolean;
  holder: string;
  grantedAt: string;
  expiresAt: string;
  remainingMinutes: number;
  leaseId: string;
  reason: string;
}

export interface DeviceState {
  nodes: ExecutorNode[];
  desktopMonitoring?: DesktopMonitoring;
  keepAwakeLease: MonitorKeepAwakeLease;
  screenshotCapability: {
    availableInDemo: boolean;
    liveRequiresBridge: boolean;
    reason: string;
  };
  observedAt: string;
}

export interface DesktopWatch {
  id: string;
  title: string;
  state: 'watching' | 'completed' | 'failed' | 'interrupted' | 'cancelled' | 'stopped' | 'expired';
  autoResume: boolean;
  expiresAt: string;
  connectionUnconfirmed: boolean;
  resumeConfirmed: number;
  resumeUnconfirmed: number;
  noticeUnconfirmed: number;
  lastNoticeAt: string | null;
}

export interface DesktopMonitoring {
  available: boolean;
  workerState: 'running' | 'stopped' | 'unknown';
  total: number;
  hasMore: boolean;
  watches: DesktopWatch[];
  observedAt: string;
  message?: string;
}
