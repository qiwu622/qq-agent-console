import { useEffect, useRef, useState } from 'react';
import { Transport } from '../api/transport';
import { KnowledgeSaveReceipt, KnowledgeWrite } from '../types/knowledge';

type Pending = { requestId: string; operation: KnowledgeWrite['operation']; id?: string; expectedVersion?: number; label: string };
const unknownMessage = '资料操作结果尚未确认。请先核对原请求，避免另建条目或覆盖后来的修改。';

function readPending(key: string): Pending | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw || raw.length > 4000) return null;
    const value = JSON.parse(raw);
    if (!['create', 'update', 'delete'].includes(value.operation) || typeof value.requestId !== 'string'
      || value.requestId.length < 8 || value.requestId.length > 160 || typeof value.label !== 'string') return null;
    if (value.operation !== 'create' && (typeof value.id !== 'string' || !value.id || value.id.length > 160
      || !Number.isInteger(value.expectedVersion) || value.expectedVersion < 0)) return null;
    return { requestId: value.requestId, operation: value.operation, id: value.id, expectedVersion: value.expectedVersion, label: value.label.slice(0, 160) };
  } catch { return null; }
}

export function useKnowledgeSave(transport: Transport, mode: string, instance: string) {
  const storageKey = `qq-knowledge-save:v1:${mode}:${instance}`;
  const keyRef = useRef(storageKey);
  const pendingRef = useRef<Pending | null>(null);
  const draftRef = useRef<KnowledgeWrite | null>(null);
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    keyRef.current = storageKey;
    pendingRef.current = readPending(storageKey);
    draftRef.current = null;
    setPending(pendingRef.current);
    setError(pendingRef.current ? unknownMessage : '');
  }, [storageKey]);

  const clear = (intent: Pending, key: string) => {
    try { if (readPending(key)?.requestId === intent.requestId) sessionStorage.removeItem(key); } catch { /* In-memory controls remain usable. */ }
    if (pendingRef.current?.requestId === intent.requestId && keyRef.current === key) {
      pendingRef.current = null; draftRef.current = null;
      if (mounted.current) { setPending(null); setError(''); }
    }
  };
  const verified = (result: KnowledgeSaveReceipt, intent: Pending) => {
    const version = intent.operation === 'create' ? 1 : intent.expectedVersion! + (intent.operation === 'delete' ? 0 : 1);
    if (!result || result.requestId !== intent.requestId || result.operation !== intent.operation
      || typeof result.id !== 'string' || !result.id || (intent.id && result.id !== intent.id) || result.version !== version
      || (result.currentVersion !== null && (!Number.isInteger(result.currentVersion) || result.currentVersion < 1))
      || result.deleted !== (intent.operation === 'delete')
      || (!result.deleted && (!result.entry || result.entry.id !== result.id || result.entry.version !== result.version))) {
      throw { code: 'SAVE_RECEIPT_MISMATCH', message: '资料操作凭据不匹配，结果仍需核对' };
    }
    return result;
  };
  const attempt = async (intent: Pending, action: 'write' | 'read' | 'retry'): Promise<KnowledgeSaveReceipt | null> => {
    if (busyRef.current) return null;
    const key = storageKey;
    const draft = draftRef.current;
    busyRef.current = true; setBusy(true); setError('');
    try {
      const lookup = async () => verified(await transport.getKnowledgeSave(intent.requestId), intent);
      const write = async (first: boolean) => {
        if (!draft) throw new Error('刷新后不保留资料正文，请先查询原操作结果');
        try { return verified(await transport.mutateKnowledge(intent.requestId, draft), intent); }
        catch (writeError: any) {
          try { return await lookup(); }
          catch (readError: any) {
            if (first && readError.code === 'SAVE_UNKNOWN' && writeError.status >= 400 && writeError.status < 500 && writeError.status !== 408) {
              clear(intent, key); throw writeError;
            }
            throw readError;
          }
        }
      };
      let result: KnowledgeSaveReceipt;
      if (action === 'write') result = await write(true);
      else {
        try { result = await lookup(); }
        catch (failure: any) {
          if (action !== 'retry' || failure.code !== 'SAVE_UNKNOWN' || !draft) throw failure;
          result = await write(false);
        }
      }
      clear(intent, key);
      return keyRef.current === key ? result : null;
    } catch (failure: any) {
      if (pendingRef.current?.requestId !== intent.requestId) throw failure;
      if (mounted.current && keyRef.current === key) setError(unknownMessage);
      return null;
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  };
  const save = async (draft: KnowledgeWrite, label: string) => {
    if (pendingRef.current || busyRef.current) throw new Error('请先核对上一条资料操作结果');
    const intent: Pending = { requestId: crypto.randomUUID(), operation: draft.operation, label,
      ...(draft.operation === 'create' ? {} : { id: draft.id, expectedVersion: draft.expectedVersion }) };
    draftRef.current = JSON.parse(JSON.stringify(draft));
    pendingRef.current = intent; setPending(intent);
    // Only identifiers are persisted. Reload restores read-only recovery;
    // the knowledge body and the write itself are never restored or replayed.
    try { sessionStorage.setItem(storageKey, JSON.stringify(intent)); } catch { /* Keep current-page recovery. */ }
    return attempt(intent, 'write');
  };
  return {
    pending, busy, error, save, canRetry: !!draftRef.current,
    recover: (action: 'read' | 'retry') => pendingRef.current ? attempt(pendingRef.current, action) : Promise.resolve(null),
    dismiss: () => { if (!busyRef.current && pendingRef.current) clear(pendingRef.current, storageKey); },
  };
}
