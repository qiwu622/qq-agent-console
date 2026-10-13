export type KnowledgeKind =
  | 'instruction'
  | 'api_spec'
  | 'project_context'
  | 'snippet';

export type KnowledgeScope =
  | 'global'
  | 'group_specific'
  | 'task_template';

export type KnowledgeSource =
  | 'manual'
  | 'session_harvest'
  | 'sync';

export interface KnowledgeEntry {
  id: string;
  title: string;
  kind: KnowledgeKind;
  scope: KnowledgeScope;
  source: KnowledgeSource;
  version: number;
  updatedAt: string;
  owner: string;
  content: string;
  tags: string[];
}

export interface KnowledgeList {
  items: KnowledgeEntry[];
  total?: number;
  limit: number;
  hasMore: boolean;
}

export type KnowledgeWrite =
  | { operation: 'create'; patch: Omit<KnowledgeEntry, 'id' | 'version' | 'updatedAt'> }
  | { operation: 'update'; id: string; expectedVersion: number; patch: Partial<KnowledgeEntry> }
  | { operation: 'delete'; id: string; expectedVersion: number };

export interface KnowledgeSaveReceipt {
  requestId: string;
  operation: KnowledgeWrite['operation'];
  id: string;
  version: number;
  deleted: boolean;
  entry: KnowledgeEntry | null;
  currentVersion: number | null;
}
