export type ResourceKind = 'memory' | 'attachments' | 'failures';
export interface ResourcePage {
  kind: ResourceKind;
  items: Array<{id: string; umo: string; title: string; content: string; status: string; time: string; truncated?: boolean; size?: number; downloadPath?: string | null; taskId?: string}>;
  total: number; offset: number; hasMore: boolean;
  scopes: Array<{id: string; title: string}>;
  summary: {memories: number; blocks: number; files: number; totalBytes: number; chatFailures: number; diskFreeBytes: number | null; maxFileBytes: number; minFreeBytes: number};
}
