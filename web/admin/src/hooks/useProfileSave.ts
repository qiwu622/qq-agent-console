import { useEffect, useRef, useState } from 'react';
import { Transport } from '../api/transport';
import { ModelProfile } from '../types/model';

type Selection = Pick<ModelProfile, 'providerId' | 'modelId' | 'harnessId' | 'enableReasoning' | 'reasoningEffort'>;
export type ProfileSaveIntent = {
  id: string; label: string; expectedVersion: number; requestId: string;
} & ({ operation: 'save'; patch: Partial<Selection> } | { operation: 'restore'; historyVersion: number });
type NewIntent = Omit<Extract<ProfileSaveIntent, { operation: 'save' }>, 'requestId'>
  | Omit<Extract<ProfileSaveIntent, { operation: 'restore' }>, 'requestId'>;
const selectionKeys = ['providerId', 'modelId', 'harnessId', 'enableReasoning', 'reasoningEffort'] as const;
const select = (patch: Partial<Selection>) => Object.fromEntries(selectionKeys.filter(key => patch[key] !== undefined).map(key => [key, patch[key]])) as Partial<Selection>;
const unknownMessage = '配置保存结果尚未确认。请先核对原请求；重试原保存不会重复验证模型或覆盖后来的修改。';

function readPending(key: string): ProfileSaveIntent | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw || raw.length > 12000) return null;
    const value = JSON.parse(raw);
    if (typeof value.id !== 'string' || !value.id || value.id.length > 160 || typeof value.label !== 'string'
      || typeof value.requestId !== 'string' || value.requestId.length < 8 || value.requestId.length > 160
      || !Number.isInteger(value.expectedVersion) || value.expectedVersion < 1) return null;
    const common = { id: value.id, label: value.label.slice(0, 160), expectedVersion: value.expectedVersion, requestId: value.requestId };
    if (value.operation === 'restore' && Number.isInteger(value.historyVersion) && value.historyVersion > 0) return { ...common, operation: 'restore', historyVersion: value.historyVersion };
    if (value.operation === 'save' && value.patch && typeof value.patch === 'object' && !Array.isArray(value.patch)) {
      const patch = select(value.patch);
      if (Object.entries(patch).some(([field, item]) => field === 'enableReasoning' ? typeof item !== 'boolean' : typeof item !== 'string' || item.length > 250)) return null;
      return { ...common, operation: 'save', patch };
    }
  } catch { /* Storage unavailable or obsolete draft: never auto-submit it. */ }
  return null;
}

export function useProfileSave(transport: Transport, mode: string, instance: string) {
  const storageKey = `qq-profile-save:v1:${mode}:${instance}`;
  const keyRef = useRef(storageKey);
  const pendingRef = useRef<ProfileSaveIntent | null>(null);
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const [pending, setPending] = useState<ProfileSaveIntent | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    keyRef.current = storageKey;
    pendingRef.current = readPending(storageKey);
    setPending(pendingRef.current);
    setError(pendingRef.current ? unknownMessage : '');
  }, [storageKey]);

  const clear = (intent: ProfileSaveIntent, key: string) => {
    try { if (readPending(key)?.requestId === intent.requestId) sessionStorage.removeItem(key); } catch { /* In-memory recovery remains available. */ }
    if (pendingRef.current?.requestId === intent.requestId && keyRef.current === key) {
      pendingRef.current = null;
      if (mounted.current) { setPending(null); setError(''); }
    }
  };
  const verified = (result: ModelProfile, intent: ProfileSaveIntent) => {
    if (!result || result.id !== intent.id || result.version !== intent.expectedVersion + 1
      || (intent.operation === 'restore' ? result.restoredFromVersion !== intent.historyVersion
        : Object.entries(intent.patch).some(([key, value]) => result[key as keyof ModelProfile] !== value))) {
      throw { code: 'SAVE_RECEIPT_MISMATCH', message: '配置保存凭据不匹配，结果仍需核对' };
    }
    return result;
  };
  const attempt = async (intent: ProfileSaveIntent, action: 'write' | 'read' | 'retry'): Promise<ModelProfile | null> => {
    if (busyRef.current) return null;
    const key = storageKey;
    busyRef.current = true; setBusy(true); setError('');
    try {
      const lookup = async () => verified(await transport.getProfileSave(intent.requestId), intent);
      const write = async (firstAttempt: boolean) => {
        try {
          const result = intent.operation === 'restore'
            ? await transport.restoreProfile(intent.id, intent.expectedVersion, intent.historyVersion, intent.requestId)
            : await transport.updateProfile(intent.id, intent.expectedVersion, intent.patch, intent.requestId);
          return verified(result, intent);
        } catch (writeError: any) {
          // Check even a 4xx: a response can fail after the commit (e.g. audit).
          try { return await lookup(); }
          catch (readError: any) {
            if (firstAttempt && readError.code === 'SAVE_UNKNOWN' && writeError.status >= 400 && writeError.status < 500 && writeError.status !== 408) {
              clear(intent, key);
              throw writeError;
            }
            throw readError;
          }
        }
      };
      let result: ModelProfile;
      if (action === 'write') result = await write(true);
      else {
        try { result = await lookup(); }
        catch (readError: any) {
          if (action !== 'retry' || readError.code !== 'SAVE_UNKNOWN') throw readError;
          // Rejecting a retry does not prove the earlier uncertain attempt
          // never committed. Keep its receipt ID until it can be reconciled.
          result = await write(false);
        }
      }
      clear(intent, key);
      return result;
    } catch (failure: any) {
      if (pendingRef.current?.requestId !== intent.requestId) throw failure;
      if (mounted.current && keyRef.current === key) setError(unknownMessage);
      return null;
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  };
  const save = async (draft: NewIntent) => {
    if (pendingRef.current || busyRef.current) throw new Error('请先核对上一条配置保存结果');
    const intent: ProfileSaveIntent = draft.operation === 'save'
      ? { ...draft, patch: select(draft.patch), requestId: crypto.randomUUID() }
      : { ...draft, requestId: crypto.randomUUID() };
    pendingRef.current = intent; setPending(intent);
    // Only selection metadata, never provider credentials, is retained. A
    // reload only restores the recovery controls; it cannot replay a write.
    try { sessionStorage.setItem(storageKey, JSON.stringify(intent)); } catch { /* Keep current-page recovery. */ }
    return attempt(intent, 'write');
  };
  const recover = (action: 'read' | 'retry') => pendingRef.current ? attempt(pendingRef.current, action) : Promise.resolve(null);
  const dismiss = () => { if (!busyRef.current && pendingRef.current) clear(pendingRef.current, storageKey); };
  return { pending, busy, error, save, recover, dismiss };
}
