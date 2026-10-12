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
