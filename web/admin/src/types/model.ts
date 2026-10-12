export type ProviderProtocol =
  | 'openai_compatible'
  | 'anthropic'
  | 'google_gemini'
  | 'custom';

export interface Provider {
  id: string;
  label: string;
  protocol: ProviderProtocol;
  baseUrl: string;
  websiteUrl?: string;
  credentialRef: string; // Reference token, never the raw key
  credentialStatus: 'valid' | 'expired' | 'untested' | 'missing';
  lastTestTime?: string;
  discoveredModelsCount: number;
  isDefault?: boolean;
  createdAt: string;
  updatedAt: string;
  version: number;
}

export type ModelCapability = 'code' | 'reasoning' | 'tools' | 'vision' | 'streaming';

export interface ModelDescriptor {
  id: string;
  name: string;
  providerId: string;
  capabilities: ModelCapability[];
  contextWindowTokens?: number;
  lastDiscoveredAt: string;
  isManual?: boolean;
}

export type HarnessAvailability = 'ready' | 'not_installed' | 'not_connected' | 'planned';

export interface HarnessDescriptor {
  id: string;
  name: string;
  availability: HarnessAvailability;
  acceptedProtocols: ProviderProtocol[];
  capabilities: string[];
  unavailableReason?: string;
  nodes: string[];
  description: string;
  version?: string;
}

export interface ModelProfile {
  id: string;
  label: string;
  scope: 'admin' | 'public' | 'project';
  providerId: string;
  modelId: string;
  harnessId: string;
  enableReasoning: boolean;
  reasoningEffort?: 'off' | 'low' | 'medium' | 'high' | 'xhigh' | 'max' | 'ultra';
  configuredDefault: boolean;
  effectiveSessionHarnessId?: string; // Last acknowledged execution; not proof of a currently running session
  effectiveSessionModelId?: string;
  effectiveSessionProviderId?: string;
  effectiveSessionProfileVersion?: number | null;
  validation?: ModelValidation | null;
  appliedAt?: string | null;
  applicationStatus: 'effective' | 'pending' | 'failed' | 'future_only';
  publicationStatus?: 'published' | 'unpublished' | 'disabled';
  publishedVersion?: number | null;
  publicationMessage?: string | null;
  currentProfileVersion?: number;
  restoredFromVersion?: number;
  version: number;
  updatedAt: string;
}

export interface ModelValidation {
  id: string;
  status: 'queued' | 'running' | 'passed' | 'failed' | 'interrupted' | 'stale';
  level: 'provider_endpoint';
  executorStatus: 'not_verified';
  checks: { capability: 'text' | 'tools' | 'images'; status: 'passed' | 'failed'; durationMs: number; message: string }[];
  observedAt?: string;
  completedAt?: string;
  totalDurationMs?: number;
}

export interface BehaviorPolicy {
  id: string;
  name: string;
  promptVersion: string;
  promptDiffSummary: string;
  systemPromptSnapshot: string;
  maxTurnCount: number;
  timeoutSeconds: number;
  toolExecutionPolicy: 'strict_whitelist' | 'standard' | 'unrestricted';
  notificationPolicy: 'all_events' | 'action_and_finish_only' | 'silent';
  backendInvariants: {
    hardAuthorizationGuaranteed: true;
    messageDedupEnforced: true;
    completionCheckInvariant: true;
    protocolFilterApplied: true;
  };
  updatedAt: string;
}

export interface ProviderDiscoverPayload {
  providerId?: string;
  label: string;
  protocol: ProviderProtocol;
  baseUrl: string;
  websiteUrl?: string;
  credentialRef?: string;
  apiKey?: string; // only in ephemeral request body, never persisted
}

export interface ProviderDiscoverResult {
  provider?: Provider | null;
  models: ModelDescriptor[];
  observedAt: string;
  source: 'remote' | 'mock';
  serverNotice?: string;
}
