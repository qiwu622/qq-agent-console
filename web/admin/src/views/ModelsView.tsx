import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useApp } from '../context/AppContext';
import {
  Provider,
  ProviderProtocol,
  HarnessDescriptor,
  ModelProfile,
  BehaviorPolicy,
  ProviderDiscoverPayload,
  ProviderDiscoverResult,
  ModelDescriptor,
  ModelValidation,
} from '../types/model';
import { ApiError } from '../types/api';
import { MOCK_MODELS } from '../mock/fixtures';
import {
  Boxes,
  Server,
  Cpu,
  Shield,
  Search,
  Plus,
  CheckCircle2,
  AlertTriangle,
  AlertCircle,
  Key,
  Edit2,
  Check,
  Loader2,
  RefreshCw,
  Sparkles,
} from 'lucide-react';
import { Badge, HarnessAvailabilityBadge } from '../components/Badge';
import { Button } from '../components/Button';
import { Modal } from '../components/Modal';
import { EmptyState } from '../components/EmptyState';
import { ModelValidationResult } from '../components/ModelValidationResult';
import { useVisiblePolling } from '../hooks/useVisiblePolling';
import { useProfileSave } from '../hooks/useProfileSave';

type ModelTab = 'providers' | 'profiles' | 'harnesses' | 'behavior';
const supportsReasoningOff = (harnessId: string) => harnessId.replace(/_/g, '-') === 'deepseek-harness';
const reasoningOptions = (harnessId: string): NonNullable<ModelProfile['reasoningEffort']>[] => supportsReasoningOff(harnessId)
  ? ['low', 'high', 'max'] : harnessId.replace(/_/g, '-') === 'claude-code'
  ? ['low', 'medium', 'high', 'xhigh', 'max'] : ['low', 'medium', 'high', 'xhigh', 'max', 'ultra'];

export const ModelsView: React.FC = () => {
  const { transport, addToast, mode, bootstrap } = useApp();
  const profileSave = useProfileSave(transport, mode, bootstrap?.instance.id || '');

  const [activeTab, setActiveTab] = useState<ModelTab>('providers');

  // Core domain data
  const [providers, setProviders] = useState<Provider[]>([]);
  const [profiles, setProfiles] = useState<ModelProfile[]>([]);
  const [harnesses, setHarnesses] = useState<HarnessDescriptor[]>([]);
  const [behaviorPolicy, setBehaviorPolicy] = useState<BehaviorPolicy | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [profileRefreshFailed, setProfileRefreshFailed] = useState(false);
  const profileRequestRef = useRef(0);

  // Discovery State & Protection against stale responses
  const [discovering, setDiscovering] = useState(false);
  const [discoverResult, setDiscoverResult] = useState<ProviderDiscoverResult | null>(null);
  const [discoverError, setDiscoverError] = useState<ApiError | null>(null);
  const inFlightRequestId = useRef<string | null>(null);
  const abortControllerRef = useRef<AbortController | null>(null);

  // Pending guards for saves (Review 2 point 4)
  const [savingProvider, setSavingProvider] = useState(false);
  const [providerSaveUnknown, setProviderSaveUnknown] = useState(false);
  const providerSaveRef = useRef<{
    requestId: string; id?: string; version?: number;
    draft: Partial<Provider> & { apiKey?: string; requestId: string };
  } | null>(null);
  const [savingProfile, setSavingProfile] = useState(false);
  const [publishingProfile, setPublishingProfile] = useState<string | null>(null);
  const [interfaceValidation, setInterfaceValidation] = useState<ModelValidation | null>(null);
  const [validatingInterface, setValidatingInterface] = useState(false);
  const [historyProfile, setHistoryProfile] = useState<ModelProfile | null>(null);
  const [profileHistory, setProfileHistory] = useState<ModelProfile[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const historyRequestRef = useRef(0);
  const mountedRef = useRef(true);
  const validationAdmissionRef = useRef<{ selection: string; requestId: string } | null>(null);
  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false; }; }, []);

  const runInterfaceValidation = async (draft: Partial<ModelProfile>) => {
    setValidatingInterface(true);
    setInterfaceValidation(null);
    const selection = JSON.stringify([mode, draft.providerId, draft.modelId, draft.harnessId, draft.reasoningEffort, draft.enableReasoning]);
    const previous = validationAdmissionRef.current?.selection === selection ? validationAdmissionRef.current : null;
    const admission = previous || { selection, requestId: crypto.randomUUID() };
    validationAdmissionRef.current = admission;
    const unknown = () => ({ code: 'VALIDATION_OUTCOME_UNKNOWN', message: '验证提交结果尚未确认，配置未保存。恢复连接后再次验证会先核对原请求。' });
    try {
      let result: ModelValidation | null = null;
      if (previous) {
        try { result = await transport.getModelValidationByRequest(admission.requestId); }
        catch (err: any) { if (err.code !== 'VALIDATION_UNKNOWN') throw unknown(); }
      }
      if (!result) {
        try { result = await transport.startModelValidation(draft, admission.requestId); }
        catch (err: any) {
          if (err.status >= 400 && err.status < 500 && err.status !== 408) {
            validationAdmissionRef.current = null;
            throw err;
          }
          try { result = await transport.getModelValidationByRequest(admission.requestId); }
          catch { throw unknown(); }
        }
      }
      for (let poll = 0; poll < 200; poll++) {
        if (!mountedRef.current) throw new Error('页面已切换；配置未保存');
        setInterfaceValidation(result);
        if (!['queued', 'running'].includes(result.status)) break;
        await new Promise(resolve => setTimeout(resolve, 1500));
        if (!mountedRef.current) throw new Error('页面已切换；配置未保存');
        try { result = await transport.getModelValidation(result.id); }
        catch { throw { code: 'VALIDATION_READ_UNKNOWN', message: '验证结果暂时无法读取，配置未保存。再次验证会继续核对原记录。' }; }
      }
      if (!mountedRef.current) throw new Error('页面已切换；配置未保存');
      setInterfaceValidation(result);
      if (!['queued', 'running'].includes(result.status)) validationAdmissionRef.current = null;
      if (result.status !== 'passed') throw new Error(['queued', 'running'].includes(result.status) ? '接口验证仍在进行，配置尚未保存；请稍后核对验证结果。' : result.status === 'stale' ? '服务商配置在验证期间变更，请重新验证；策略尚未保存。' : '文字或工具调用验证未通过，配置尚未保存。');
      return result;
    } finally {
      if (mountedRef.current) setValidatingInterface(false);
    }
  };

  const openHistory = async (profile: ModelProfile) => {
    const request = ++historyRequestRef.current;
    setHistoryProfile(profile); setProfileHistory([]); setHistoryLoading(true); setHistoryError(null);
    try {
      const history = await transport.getProfileHistory(profile.id);
      if (mountedRef.current && request === historyRequestRef.current) setProfileHistory(history);
    } catch (err: any) {
      if (mountedRef.current && request === historyRequestRef.current) setHistoryError(err.message || '读取配置历史失败');
    } finally {
      if (mountedRef.current && request === historyRequestRef.current) setHistoryLoading(false);
    }
  };

  const closeHistory = () => {
    ++historyRequestRef.current;
    setHistoryProfile(null); setProfileHistory([]); setHistoryLoading(false); setHistoryError(null);
  };

  const notifyProfileSave = (result: ModelProfile, message: string) => {
    if (result.currentProfileVersion != null && result.currentProfileVersion !== result.version) {
      addToast({ type: 'warn', message: `已核对：该次保存为 v${result.version}，当前已有 v${result.currentProfileVersion}。未覆盖新版本。` });
      setActiveTab('profiles');
    } else if (result.publicationStatus && result.publicationStatus !== 'published') {
      addToast({ type: 'warn', message: result.publicationMessage || '配置已保存，但尚未发布到运行时。' });
      setActiveTab('profiles');
    } else addToast({ type: 'success', message });
  };

  const recoverProfileSave = async (action: 'read' | 'retry') => {
    if (profileSave.busy || savingProfile || savingProvider) return;
    setSavingProfile(true);
    try {
      const result = await profileSave.recover(action);
      if (result) notifyProfileSave(result, `已核对配置保存 v${result.version}，未重复验证模型。`);
      await loadAll();
    } catch (err: any) { addToast({ type: 'error', message: err.message || '原保存请求被拒绝，请核对当前版本后调整配置。' }); }
    finally { setSavingProfile(false); }
  };

  const retryProfilePublication = async (profile: ModelProfile) => {
    if (publishingProfile || savingProfile || savingProvider || profileSave.pending) return;
    setPublishingProfile(profile.id);
    try {
      const result = await transport.publishProfile(profile.id, profile.version);
      notifyProfileSave(result, '配置已发布，等待后续轮次的执行器确认。');
    } catch (err: any) {
      if (err.status >= 400 && err.status < 500 && err.status !== 408) {
        addToast({ type: 'error', message: err.message || '发布被拒绝，请刷新后核对配置。' });
      } else {
        // Lost publication responses can be reconciled by a read; never save
        // the form or repeat interface probes as part of this recovery.
        const current = await transport.getProfiles().then(items => items.find(p => p.id === profile.id)).catch(() => undefined);
        if (current?.version === profile.version && current.publicationStatus === 'published') {
          addToast({ type: 'success', message: '已核对：此版本配置已经发布，等待执行器确认。' });
        } else addToast({ type: 'warn', message: '发布结果尚未确认，请刷新核对；重试发布不会重复保存配置或调用模型。' });
      }
    } finally {
      if (mountedRef.current) { await loadAll(); setPublishingProfile(null); }
    }
  };

  const restoreHistory = async (entry: ModelProfile) => {
    if (!historyProfile || savingProfile || profileSave.pending) return;
    setSavingProfile(true);
    try {
      const result = await profileSave.save({ operation: 'restore', id: historyProfile.id, label: historyProfile.label, expectedVersion: historyProfile.version, historyVersion: entry.version });
      if (result) notifyProfileSave(result, `已恢复历史 v${entry.version} 的配置，仅对新任务生效`);
      closeHistory();
      await loadAll();
    } catch (err: any) { addToast({ type: 'error', message: err.message || '恢复配置失败' }); }
    finally { setSavingProfile(false); }
  };

  // Target Profile ID to bind discovered model directly from provider modal (Review 2 point 2)
  const [targetProfileId, setTargetProfileId] = useState<string>('');

  // Invalidate and abort in-flight discovery (Review 2 point 3 & Review 4 Item 1)
  const invalidateInFlightDiscovery = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    inFlightRequestId.current = null;
    setDiscovering(false);
    setDiscoverResult(null);
    setDiscoverError(null);
    setSelectedModelId('');
    setManualModelId('');
  }, []);

  // Discovered models cache per provider with honest provenance (Review 2, Review 3 Item 8, Review 4 Item 4)
  const [discoveredModelsByProvider, setDiscoveredModelsByProvider] = useState<
    Record<string, { models: ModelDescriptor[]; observedAt: string; source: 'remote' | 'mock' }>
  >((): Record<string, { models: ModelDescriptor[]; observedAt: string; source: 'remote' | 'mock' }> => {
    if (mode === 'demo') {
      const demoMap: Record<string, { models: ModelDescriptor[]; observedAt: string; source: 'remote' | 'mock' }> = {
        'provider-open-router': {
          models: MOCK_MODELS.filter((m) => m.providerId === 'provider-open-router'),
          observedAt: '2026-09-20T10:45:00.000Z',
          source: 'mock',
        },
        'provider-anthropic-direct': {
          models: MOCK_MODELS.filter((m) => m.providerId === 'provider-anthropic-direct'),
          observedAt: '2026-09-20T10:30:00.000Z',
          source: 'mock',
        },
      };
      return demoMap;
    }
    const emptyMap: Record<string, { models: ModelDescriptor[]; observedAt: string; source: 'remote' | 'mock' }> = {};
    return emptyMap;
  });

  // On mode switch: clear discovery cache, drafts, and only seed mock if in demo mode (Review 3 Item 8 & Review 4 Item 1)
  useEffect(() => {
    invalidateInFlightDiscovery();
    if (mode === 'demo') {
      const demoMap: Record<string, { models: ModelDescriptor[]; observedAt: string; source: 'remote' | 'mock' }> = {
        'provider-open-router': {
          models: MOCK_MODELS.filter((m) => m.providerId === 'provider-open-router'),
          observedAt: '2026-09-20T10:45:00.000Z',
          source: 'mock',
        },
        'provider-anthropic-direct': {
          models: MOCK_MODELS.filter((m) => m.providerId === 'provider-anthropic-direct'),
          observedAt: '2026-09-20T10:30:00.000Z',
          source: 'mock',
        },
      };
      setDiscoveredModelsByProvider(demoMap);
    } else {
      const emptyMap: Record<string, { models: ModelDescriptor[]; observedAt: string; source: 'remote' | 'mock' }> = {};
      setDiscoveredModelsByProvider(emptyMap);
    }
  }, [mode, invalidateInFlightDiscovery]);

  // Provider Modal (Add/Edit)
  const [showProviderModal, setShowProviderModal] = useState(false);
  const [editingProvider, setEditingProvider] = useState<Provider | null>(null);
  const [providerForm, setProviderForm] = useState<{
    label: string;
    protocol: ProviderProtocol;
    baseUrl: string;
    websiteUrl: string;
    apiKey: string; // ephemeral in form only, never stored in localStorage/URL/console!
  }>({
    label: '',
    protocol: 'openai_compatible',
    baseUrl: '',
    websiteUrl: '',
    apiKey: '',
  });

  const providerFormRef = useRef(providerForm);
  providerFormRef.current = providerForm;

  const editingProviderRef = useRef(editingProvider);
  editingProviderRef.current = editingProvider;

  // Model Selection & Search state inside modal or profile edit
  const [modelSearchQuery, setModelSearchQuery] = useState('');
  const [selectedModelId, setSelectedModelId] = useState<string>('');
  const [manualModelMode, setManualModelMode] = useState(false);
  const [manualModelId, setManualModelId] = useState('');

  // Profile Edit / Create Modal
  const [showProfileModal, setShowProfileModal] = useState(false);
  const [editingProfile, setEditingProfile] = useState<ModelProfile | null>(null);
  const [profileForm, setProfileForm] = useState<{
    label: string;
    scope: 'admin' | 'public' | 'project';
    providerId: string;
    modelId: string;
    harnessId: string;
    enableReasoning: boolean;
    reasoningEffort?: ModelProfile['reasoningEffort'];
  }>({
    label: '',
    scope: 'admin',
    providerId: '',
    modelId: '',
    harnessId: 'codex',
    enableReasoning: false,
    reasoningEffort: 'medium',
  });
  const [profileValidation, setProfileValidation] = useState<{
    compatible: boolean;
    warnings: string[];
    fieldErrors: Record<string, string>;
  } | null>(null);

  // Harness Session Migration Modal (Review 3 Item 6: route to actual updateProfile)
  const [migrationModalHarness, setMigrationModalHarness] = useState<HarnessDescriptor | null>(null);
  const [migrationTargetProfileId, setMigrationTargetProfileId] = useState<string>('');

  // Validation belongs to the exact draft that was submitted. A changed
  // endpoint, model, or harness must never inherit its predecessor's result.
  useEffect(() => {
    setInterfaceValidation(null);
    setProfileValidation(null);
  }, [profileForm, providerForm, selectedModelId, targetProfileId, migrationTargetProfileId]);

  const canManageProviders = bootstrap?.capabilities.canManageProviders ?? false;
  const canManageProfiles = bootstrap?.capabilities.canManageProfiles ?? false;

  const loadAll = useCallback(async () => {
    const profileRequest = ++profileRequestRef.current;
    setLoading(true);
    setError(null);
    try {
      const [pList, prList, hList, bPolicy] = await Promise.all([
        transport.getProviders(),
        transport.getProfiles(),
        transport.getHarnesses(),
        transport.getBehaviorPolicy(),
      ]);
      setProviders(pList);
      if (profileRequest === profileRequestRef.current) { setProfiles(prList); setProfileRefreshFailed(false); }
      setHarnesses(hList);
      setBehaviorPolicy(bPolicy);
    } catch (err: any) {
      setError(err.message || '加载模型与行为配置失败');
    } finally {
      setLoading(false);
    }
  }, [transport]);

  useVisiblePolling(async () => {
    const request = ++profileRequestRef.current;
    try {
      const latest = await transport.getProfiles();
      if (mountedRef.current && request === profileRequestRef.current) {
        setProfiles(latest); setProfileRefreshFailed(false);
      }
    } catch {
      if (mountedRef.current && request === profileRequestRef.current) setProfileRefreshFailed(true);
    }
  }, activeTab === 'profiles' && !loading, 5000);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  // Clean up draft secret & abort in-flight requests on modal close or unmount
  const closeProviderModal = () => {
    if (providerSaveUnknown && providerSaveRef.current) {
      setShowProviderModal(false);
      return;
    }
    providerSaveRef.current = null;
    setProviderSaveUnknown(false);
    invalidateInFlightDiscovery();
    setShowProviderModal(false);
    setEditingProvider(null);
    setModelSearchQuery('');
    setSelectedModelId('');
    setManualModelMode(false);
    setManualModelId('');
    setTargetProfileId('');
    setSavingProvider(false);
    setProviderForm({
      label: '',
      protocol: 'openai_compatible',
      baseUrl: '',
      websiteUrl: '',
      apiKey: '',
    });
  };

  useEffect(() => {
    return () => {
      invalidateInFlightDiscovery();
    };
  }, [invalidateInFlightDiscovery]);

  const openAddProvider = () => {
    if (providerSaveRef.current) { setShowProviderModal(true); return; }
    setInterfaceValidation(null);
    invalidateInFlightDiscovery();
    setEditingProvider(null);
    setTargetProfileId('');
    setProviderForm({
      label: '自定义 API 服务商',
      protocol: 'openai_compatible',
      baseUrl: 'https://api.model-provider.invalid/v1',
      websiteUrl: 'https://model-provider.invalid',
      apiKey: '',
    });
    setShowProviderModal(true);
  };

  const openEditProvider = (p: Provider) => {
    if (providerSaveRef.current) { setShowProviderModal(true); return; }
    setInterfaceValidation(null);
    invalidateInFlightDiscovery();
    setEditingProvider(p);
    setTargetProfileId('');
    setProviderForm({
      label: p.label,
      protocol: p.protocol,
      baseUrl: p.baseUrl,
      websiteUrl: p.websiteUrl || '',
      apiKey: '', // API key is never populated from backend
    });
    // If we have cached models for this provider, show them
    if (discoveredModelsByProvider[p.id]) {
      setDiscoverResult({
        models: discoveredModelsByProvider[p.id].models,
        observedAt: discoveredModelsByProvider[p.id].observedAt,
        source: discoveredModelsByProvider[p.id].source,
        serverNotice: '已加载历史探活模型记录',
      });
    }
    setShowProviderModal(true);
  };

  // Explicit Test/Discover Models Flow with Request ID tracking and race protection (Review 2 point 3 & Review 4 Item 1)
  const handleTestAndDiscover = async () => {
    if (!providerForm.baseUrl.trim()) {
      addToast({ type: 'warn', message: '必须填写 API Base URL' });
      return;
    }

    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    const reqId = `req-disc-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    inFlightRequestId.current = reqId;

    setDiscovering(true);
    setDiscoverError(null);
    setDiscoverResult(null);

    const snapshotBaseUrl = providerForm.baseUrl.trim();
    const snapshotProtocol = providerForm.protocol;
    const snapshotApiKey = providerForm.apiKey;
    const snapshotProviderId = editingProvider?.id || '';
    const snapshotFingerprint = `${snapshotProviderId}:${snapshotProtocol}:${snapshotBaseUrl}:${snapshotApiKey}`;

    const payload: ProviderDiscoverPayload = {
      providerId: editingProvider?.id,
      label: providerForm.label,
      protocol: providerForm.protocol,
      baseUrl: providerForm.baseUrl,
      websiteUrl: providerForm.websiteUrl,
      apiKey: providerForm.apiKey ? providerForm.apiKey : undefined,
    };

    try {
      const result = await transport.discoverModels(payload, controller.signal);

      // Verify not aborted and form hasn't changed (Review 2 point 3 & Review 4 Item 1)
      const currentFingerprint = `${editingProviderRef.current?.id || ''}:${providerFormRef.current.protocol}:${providerFormRef.current.baseUrl.trim()}:${providerFormRef.current.apiKey}`;
      if (
        inFlightRequestId.current !== reqId ||
        controller.signal.aborted ||
        currentFingerprint !== snapshotFingerprint
      ) {
        return; // drop stale response!
      }

      setDiscoverResult(result);
      if (result.provider && result.provider.id === editingProviderRef.current?.id) {
        setEditingProvider(result.provider);
        setProviders(prev => prev.map(p => p.id === result.provider!.id ? result.provider! : p));
      }
      if (editingProviderRef.current?.id) {
        setDiscoveredModelsByProvider((prev) => ({
          ...prev,
          [editingProviderRef.current!.id]: {
            models: result.models,
            observedAt: result.observedAt,
            source: result.source,
          },
        }));
      }

      if (result.models.length > 0) {
        addToast({
          type: 'success',
          message: `模型拉取成功：获取到 ${result.models.length} 个模型 (来源: ${
            result.source === 'mock' ? '模拟仿真' : '远程后端'
          })`,
        });
      }
    } catch (err: any) {
      if (err.name === 'AbortError' || controller.signal.aborted) return;

      const currentFingerprint = `${editingProviderRef.current?.id || ''}:${providerFormRef.current.protocol}:${providerFormRef.current.baseUrl.trim()}:${providerFormRef.current.apiKey}`;
      if (inFlightRequestId.current !== reqId || currentFingerprint !== snapshotFingerprint) {
        return; // drop stale error!
      }

      setDiscoverError(err as ApiError);
      addToast({
        type: 'error',
        message: err.message || '模型拉取失败',
      });
    } finally {
      if (inFlightRequestId.current === reqId) {
        setDiscovering(false);
      }
    }
  };

  const handleSaveProvider = async (action: 'save' | 'reconcile' | 'retry' = 'save') => {
    if (savingProvider) return;
    if (targetProfileId && selectedModelId && profileSave.pending) {
      addToast({ type: 'warn', message: '请先核对上一条配置保存结果' }); return;
    }
    if (!providerForm.label.trim() || !providerForm.baseUrl.trim()) {
      addToast({ type: 'warn', message: '请填写服务商名称与 Base URL' });
      return;
    }

    // Capability check: Review 4 Item 3
    if (targetProfileId && selectedModelId && !canManageProfiles) {
      addToast({ type: 'error', message: '无权限绑定模型策略 (canManageProfiles=false)' });
      return;
    }

    setSavingProvider(true);
    const pending = providerSaveRef.current || {
      requestId: crypto.randomUUID(), id: editingProvider?.id, version: editingProvider?.version,
      draft: { ...providerForm, apiKey: providerForm.apiKey || undefined, requestId: '' },
    };
    pending.draft.requestId = pending.requestId;
    providerSaveRef.current = pending;
    let saved: Provider;
    try {
      const write = () => pending.id
        ? transport.updateProvider(pending.id, pending.version!, pending.draft)
        : transport.saveProvider(pending.draft);
      if (action !== 'save') {
        try { saved = await transport.getProviderSave(pending.requestId); }
        catch (err: any) {
          if (action !== 'retry' || err.code !== 'SAVE_UNKNOWN') throw err;
          saved = await write();
        }
      } else {
        try { saved = await write(); }
        catch (err: any) {
          // A definite validation/auth rejection has no committed save. A lost
          // response, invalid JSON or upstream 5xx must be reconciled first.
          if (err.status >= 400 && err.status < 500 && err.status !== 408) {
            providerSaveRef.current = null;
            throw err;
          }
          saved = await transport.getProviderSave(pending.requestId);
        }
      }
      if (!mountedRef.current) return;
      providerSaveRef.current = null;
      setProviderSaveUnknown(false);
      setProviderForm(prev => ({ ...prev, apiKey: '' }));
      addToast({ type: 'success', message: pending.id ? '服务商信息已更新' : '新服务商已保存' });

      // Crucial (Review 4 Item 3): Retain saved provider identity so partial profile failures do not create duplicates on retry
      setEditingProvider(saved);
      setProviders((prev) =>
        prev.some((p) => p.id === saved.id)
          ? prev.map((p) => (p.id === saved.id ? saved : p))
          : [...prev, saved]
      );

      // Record discovered models in memory for this saved provider
      if (discoverResult) {
        setDiscoveredModelsByProvider((prev) => ({
          ...prev,
          [saved.id]: {
            models: discoverResult.models,
            observedAt: discoverResult.observedAt,
            source: discoverResult.source,
          },
        }));
      }
    } catch (err: any) {
      if (!mountedRef.current) return;
      const unknown = providerSaveRef.current !== null;
      setProviderSaveUnknown(unknown);
      if (!unknown) addToast({ type: 'error', message: err.message || '保存服务商失败' });
      setSavingProvider(false);
      return;
    }

    // Connect selected model to target profile if requested (Review 2 point 2 & Review 4 Item 3)
    if (targetProfileId && selectedModelId) {
      if (!canManageProfiles) {
        addToast({ type: 'warn', message: '服务商已保存，但因无策略管理权限未绑定策略' });
        closeProviderModal();
        await loadAll();
        setSavingProvider(false);
        return;
      }

      const targetProf = profiles.find((p) => p.id === targetProfileId);
      if (targetProf) {
        const mergedDraft: Partial<ModelProfile> = {
          ...targetProf,
          providerId: saved.id,
          modelId: selectedModelId,
        };

        try {
          await runInterfaceValidation(mergedDraft);
          const val = await transport.validateProfile(mergedDraft);
          if (!val.compatible) {
            const errStr = Object.values(val.fieldErrors).join(', ') || '配置不兼容';
            addToast({
              type: 'error',
              message: `服务商已保存 (${saved.label})，但策略兼容性校验失败：${errStr}。策略未更新，请调整后重试。`,
            });
            // Partial failure: Keep modal open with editingProvider set to saved so retry modifies existing
            setSavingProvider(false);
            return;
          }

          const result = await profileSave.save({ operation: 'save', id: targetProf.id, label: targetProf.label, expectedVersion: targetProf.version, patch: {
            providerId: saved.id,
            modelId: selectedModelId,
          } });
          if (result) notifyProfileSave(result, `已将所选模型 [${selectedModelId}] 绑定并保存到策略 [${targetProf.label}] (仅对未来新任务生效)`);
        } catch (profErr: any) {
          addToast({
            type: 'error',
            message: `服务商已保存 (${saved.label})，但更新策略失败：${
              profErr.message || '未知错误'
            }。可再次点击保存重试绑定。`,
          });
          // Partial failure: keep modal open with editingProvider = saved
          setSavingProvider(false);
          return;
        }
      }
    }

    closeProviderModal();
    await loadAll();
    setSavingProvider(false);
  };

  // Profile Save Workflow
  const openEditProfile = (prof: ModelProfile) => {
    setEditingProfile(prof);
    setProfileForm({
      label: prof.label,
      scope: prof.scope,
      providerId: prof.providerId,
      modelId: prof.modelId,
      harnessId: prof.harnessId,
      enableReasoning: supportsReasoningOff(prof.harnessId) ? prof.enableReasoning : true,
      reasoningEffort: reasoningOptions(prof.harnessId).includes(prof.reasoningEffort || 'medium') ? prof.reasoningEffort || 'medium' : reasoningOptions(prof.harnessId)[0],
    });
    setProfileValidation(null);
    setInterfaceValidation(null);
    setShowProfileModal(true);
  };

  // Error-safe validation + save flow with pending guard (Review 2 point 4)
  const handleValidateAndSaveProfile = async () => {
    if (savingProfile || profileSave.pending) return;
    setSavingProfile(true);
    setProfileValidation(null);

    try {
      await runInterfaceValidation(profileForm);
      const val = await transport.validateProfile(profileForm);
      setProfileValidation(val);

      if (!val.compatible) {
        addToast({
          type: 'error',
          message: '配置校验不通过：' + Object.values(val.fieldErrors).join(', '),
        });
        return;
      }

      if (editingProfile) {
        const result = await profileSave.save({ operation: 'save', id: editingProfile.id, label: editingProfile.label, expectedVersion: editingProfile.version, patch: profileForm });
        if (result) notifyProfileSave(result, '模型配置策略已更新（对未来新任务生效，现有会话保持当前运行配置）');
        setShowProfileModal(false);
        await loadAll();
      }
    } catch (err: any) {
      addToast({ type: 'error', message: err.message || '更新模型配置失败' });
    } finally {
      setSavingProfile(false);
    }
  };

  // Harness Session Migration Save Flow (Review 3 Item 6)
  const openMigrationModal = (harness: HarnessDescriptor) => {
    setInterfaceValidation(null);
    if (harness.availability !== 'ready') return;
    const defaultProfile = profiles.find((p) => p.configuredDefault) || profiles[0];
    setMigrationTargetProfileId(defaultProfile?.id || '');
    setMigrationModalHarness(harness);
  };

  const handleApplyHarnessMigration = async () => {
    if (!migrationModalHarness || !migrationTargetProfileId || savingProfile || profileSave.pending) return;
    const targetProf = profiles.find((p) => p.id === migrationTargetProfileId);
    if (!targetProf) return;

    setSavingProfile(true);
    try {
      const updatedForm = {
        label: targetProf.label,
        scope: targetProf.scope,
        providerId: targetProf.providerId,
        modelId: targetProf.modelId,
        harnessId: migrationModalHarness.id,
        enableReasoning: supportsReasoningOff(migrationModalHarness.id) ? targetProf.enableReasoning : true,
        reasoningEffort: reasoningOptions(migrationModalHarness.id).includes(targetProf.reasoningEffort || 'medium') ? targetProf.reasoningEffort : reasoningOptions(migrationModalHarness.id)[0],
      };

      await runInterfaceValidation(updatedForm);
      const val = await transport.validateProfile(updatedForm);
      if (!val.compatible) {
        addToast({
          type: 'error',
          message: '协议校验不兼容：' + Object.values(val.fieldErrors).join(', '),
        });
        return;
      }

      const result = await profileSave.save({ operation: 'save', id: targetProf.id, label: targetProf.label, expectedVersion: targetProf.version, patch: updatedForm });
      if (result) notifyProfileSave(result, `已将策略 [${targetProf.label}] 的默认 Harness 更新为 ${migrationModalHarness.name} (仅对未来新任务生效)`);
      setMigrationModalHarness(null);
      await loadAll();
    } catch (err: any) {
      addToast({
        type: 'error',
        message: err.message || '更新 Harness 配置失败',
      });
    } finally {
      setSavingProfile(false);
    }
  };

  // Filter models based on search query in modal
  const filteredDiscoveredModels = (discoverResult?.models || []).filter((m) => {
    if (!modelSearchQuery.trim()) return true;
    const q = modelSearchQuery.toLowerCase();
    return m.name.toLowerCase().includes(q) || m.id.toLowerCase().includes(q);
  });

  const activeProviderDiscovered = profileForm.providerId
    ? discoveredModelsByProvider[profileForm.providerId]
    : null;

  return (
    <div className="space-y-6 pb-12" data-testid="models-container">
      {profileSave.pending && <div data-testid="profile-save-recovery" role="status" className="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-console-200 space-y-2 break-words">
        <p className="font-semibold">{profileSave.busy ? '正在保存或核对配置…' : '配置保存结果尚未确认'}</p>
        <p>{profileSave.pending.label} · 原版本 v{profileSave.pending.expectedVersion}
          {profileSave.pending.operation === 'restore' ? ` · 恢复历史 v${profileSave.pending.historyVersion}` : ` · ${profileSave.pending.patch.modelId || ''} ${profileSave.pending.patch.harnessId || ''}`}</p>
        <p>{profileSave.error || '核对编号已保留在当前标签页；重新加载不会自动重发保存。'}</p>
        <p>结束核对只移除本地记录，不会撤销已发送的请求；请以当前配置和历史版本为准。</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={!canManageProfiles || profileSave.busy || savingProfile || savingProvider} onClick={() => recoverProfileSave('read')}>核对配置保存</Button>
          <Button size="sm" variant="outline" disabled={!canManageProfiles || profileSave.busy || savingProfile || savingProvider} onClick={() => recoverProfileSave('retry')}>重试原保存</Button>
          <Button size="sm" variant="ghost" disabled={profileSave.busy || savingProfile || savingProvider} onClick={() => { profileSave.dismiss(); void loadAll(); }}>结束本地核对</Button>
        </div>
      </div>}
      {/* Top Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-console-800 pb-4">
        <div>
          <h2 className="text-xl font-semibold text-console-100 tracking-tight">
            模型与行为
          </h2>
          <p className="text-xs text-console-400 mt-0.5">
            配置模型服务商凭据引用、选择模型、管理 Harness 注册表及行为策略
          </p>
        </div>

        <Button size="sm" variant="outline" onClick={loadAll} disabled={loading}>
          <RefreshCw className={`w-3.5 h-3.5 mr-1 ${loading ? 'animate-spin' : ''}`} />
          刷新配置
        </Button>
      </div>

      {/* 4 Tabs Navigation */}
      <div className="flex border-b border-console-800 gap-1 overflow-x-auto">
        <button
          onClick={() => setActiveTab('providers')}
          className={`px-4 py-2.5 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 whitespace-nowrap ${
            activeTab === 'providers'
              ? 'border-accent text-accent bg-accent/5'
              : 'border-transparent text-console-400 hover:text-console-200'
          }`}
        >
          <Server className="w-3.5 h-3.5" />
          服务商 (Providers)
        </button>

        <button
          onClick={() => setActiveTab('profiles')}
          className={`px-4 py-2.5 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 whitespace-nowrap ${
            activeTab === 'profiles'
              ? 'border-accent text-accent bg-accent/5'
              : 'border-transparent text-console-400 hover:text-console-200'
          }`}
        >
          <Boxes className="w-3.5 h-3.5" />
          模型配置 (Profiles)
        </button>

        <button
          onClick={() => setActiveTab('harnesses')}
          className={`px-4 py-2.5 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 whitespace-nowrap ${
            activeTab === 'harnesses'
              ? 'border-accent text-accent bg-accent/5'
              : 'border-transparent text-console-400 hover:text-console-200'
          }`}
        >
          <Cpu className="w-3.5 h-3.5" />
          Harness 注册表
        </button>

        <button
          onClick={() => setActiveTab('behavior')}
          className={`px-4 py-2.5 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 whitespace-nowrap ${
            activeTab === 'behavior'
              ? 'border-accent text-accent bg-accent/5'
              : 'border-transparent text-console-400 hover:text-console-200'
          }`}
        >
          <Shield className="w-3.5 h-3.5" />
          行为策略
        </button>
      </div>

      {loading ? (
        <div className="p-16 text-center">
          <Loader2 className="w-6 h-6 animate-spin text-accent mx-auto mb-2" />
          <p className="text-xs text-console-400">正在同步模型服务商与 Harness 架构...</p>
        </div>
      ) : error ? (
        <EmptyState
          isError
          title="模型服务加载失败"
          description={error}
          actionLabel="重试"
          onAction={loadAll}
        />
      ) : (
        <>
          {/* TAB 1: PROVIDERS */}
          {activeTab === 'providers' && (
            <div className="space-y-4">
              <div className="flex items-center justify-between flex-wrap gap-2">
                <div className="text-xs text-console-400">
                  服务商负责管理连接端点与后端凭证引用。API Key 仅在编辑时输入，不在前端持久保存。
                </div>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={!canManageProviders}
                  disabledReason="无服务商管理权限"
                  onClick={openAddProvider}
                >
                  <Plus className="w-3.5 h-3.5 mr-1" />
                  添加服务商
                </Button>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 2xl:grid-cols-3 gap-4">
                {providers.map((p) => (
                  <div
                    key={p.id}
                    className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3 flex flex-col justify-between hover:border-console-700 transition-colors"
                  >
                    <div className="space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <h4 className="text-sm font-semibold text-console-100">{p.label}</h4>
                          <span className="text-[11px] font-mono text-console-500">{p.id}</span>
                        </div>
                        <Badge
                          variant={
                            p.credentialStatus === 'valid'
                              ? 'success'
                              : p.credentialStatus === 'expired'
                              ? 'warning'
                              : p.credentialStatus === 'missing'
                              ? 'danger'
                              : 'neutral'
                          }
                        >
                          {p.credentialStatus === 'valid'
                            ? '正常连通'
                            : p.credentialStatus === 'expired'
                            ? '凭据过期'
                            : p.credentialStatus === 'missing'
                            ? '缺少凭据'
                            : '未验证'}
                        </Badge>
                      </div>

                      <div className="space-y-1 text-xs bg-console-950 p-2.5 rounded border border-console-850">
                        <div>
                          <span className="text-console-500">协议: </span>
                          <span className="font-mono text-console-300">{p.protocol}</span>
                        </div>
                        <div className="truncate">
                          <span className="text-console-500">端点: </span>
                          <span className="font-mono text-console-400 text-[11px]">{p.baseUrl}</span>
                        </div>
                        <div>
                          <span className="text-console-500">凭据引用: </span>
                          <span className="font-mono text-amber-400/90 text-[11px]">
                            {p.credentialRef || '未配置'}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div className="pt-2 border-t border-console-800 flex flex-wrap gap-2 items-center justify-between">
                      <span className="text-[10px] text-console-500 font-mono">
                        已发现模型: {discoveredModelsByProvider[p.id]?.models.length ?? p.discoveredModelsCount} 个
                      </span>
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={!canManageProviders}
                        disabledReason="无服务商修改权限"
                        onClick={() => openEditProvider(p)}
                      >
                        <Edit2 className="w-3.5 h-3.5 mr-1" />
                        编辑与探活
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* TAB 2: PROFILES */}
          {activeTab === 'profiles' && (
            <div className="space-y-4">
              <div className="text-xs text-console-400">
                配置默认值用于后续执行；最近一次执行确认来自实际回执，不代表会话此刻仍在运行。执行中的轮次保持原配置。
              </div>
              <p className={`text-xs ${profileRefreshFailed ? 'text-amber-300' : 'text-console-500'}`} role="status">
                {profileRefreshFailed ? '执行回执更新失败，保留上次数据；稍后自动重试。' : '执行回执每 5 秒自动更新，后台标签页暂停。'}
              </p>

              <div className="grid grid-cols-1 xl:grid-cols-2 2xl:grid-cols-3 gap-4">
                {profiles.map((prof) => (
                  <div
                    key={prof.id}
                    data-testid={`model-profile-${prof.id}`}
                    className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3 flex flex-col justify-between hover:border-console-700 transition-colors"
                  >
                    <div className="space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="flex items-center gap-2">
                            <h4 className="text-sm font-semibold text-console-100">{prof.label}</h4>
                            {prof.configuredDefault && (
                              <Badge variant="accent" size="sm">默认</Badge>
                            )}
                          </div>
                          <span className="text-[11px] font-mono text-console-500">
                            范围: {prof.scope} · v{prof.version}
                          </span>
                        </div>
                        <Badge
                          variant={prof.applicationStatus === 'effective' ? 'success' : prof.applicationStatus === 'failed' ? 'danger' : 'warning'}
                        >
                          {prof.publicationStatus === 'unpublished' ? '已保存，尚未发布' : prof.publicationStatus === 'disabled' ? '尚未接入执行器' : ({ future_only: '已保存，等待新轮次', pending: '等待执行器确认', effective: '执行器已确认', failed: '应用失败' })[prof.applicationStatus]}
                        </Badge>
                      </div>

                      <div className="space-y-1.5 text-xs bg-console-950 p-3 rounded border border-console-850 break-all">
                        <div>
                          <span className="text-console-500">服务商 ID: </span>
                          <span className="font-mono text-console-300">{prof.providerId}</span>
                        </div>
                        <div>
                          <span className="text-console-500">配置模型: </span>
                          <span className="font-mono text-sky-400 font-semibold">{prof.modelId}</span>
                        </div>
                        <div>
                          <span className="text-console-500">配置 Harness: </span>
                          <span className="font-mono text-console-200 bg-console-800 px-1 py-0.2 rounded">
                            {prof.harnessId}
                          </span>
                        </div>

                        {/* Distinct effective runtime session values (Review 1 point 3) */}
                        <div className="pt-2 border-t border-console-850 text-[11px]">
                          <div className="text-console-400 font-semibold mb-0.5">最近一次执行确认{prof.effectiveSessionProfileVersion != null ? ` · v${prof.effectiveSessionProfileVersion}` : ''}:</div>
                          <div className="text-console-400 font-mono">
                            服务商: {prof.effectiveSessionProviderId || '尚无执行回执'} · Harness: {prof.effectiveSessionHarnessId || '尚无执行回执'} · 模型: {prof.effectiveSessionModelId || '尚无执行回执'}
                          </div>
                          {prof.appliedAt && <p className="text-console-500 mt-1">确认时间：{new Date(prof.appliedAt).toLocaleString('zh-CN')}</p>}
                        </div>

                        <div>
                          <span className="text-console-500">深度推理: </span>
                          <span className="text-console-300">
                            {prof.enableReasoning
                              ? `已启用 (${prof.reasoningEffort || 'medium'})`
                              : '关闭'}
                          </span>
                        </div>
                      </div>
                    </div>

                    {prof.publicationMessage && <div className="text-xs text-amber-300 border border-amber-500/30 rounded p-3 space-y-2" role="status">
                      <p>{prof.publicationMessage}</p>
                      {prof.publicationStatus === 'unpublished' && <>
                        <p>已发布版本：{prof.publishedVersion == null ? '无法确认' : `v${prof.publishedVersion}`} · 当前保存版本：v{prof.version}</p>
                        <Button size="sm" variant="outline" disabled={!canManageProfiles || !!publishingProfile || savingProfile || savingProvider || !!profileSave.pending} onClick={() => retryProfilePublication(prof)}>
                          {publishingProfile === prof.id ? '正在核对发布…' : '重试发布'}
                        </Button>
                      </>}
                    </div>}
                    <ModelValidationResult result={prof.validation} />
                    <div className="pt-2 border-t border-console-800 flex flex-wrap gap-2 items-center justify-between">
                      <Button size="sm" variant="ghost" onClick={() => openHistory(prof)}>历史配置</Button>
                      <span className="text-[10px] text-console-500 font-mono">
                        更新: {new Date(prof.updatedAt).toLocaleTimeString('zh-CN')}
                      </span>
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={!canManageProfiles || !!profileSave.pending || savingProfile}
                        disabledReason={profileSave.pending ? '请先核对原配置保存' : '无模型配置权限'}
                        onClick={() => openEditProfile(prof)}
                      >
                        <Edit2 className="w-3.5 h-3.5 mr-1" />
                        调整配置
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* TAB 3: HARNESS REGISTRY (Review 3 Item 6: Real save workflow) */}
          {activeTab === 'harnesses' && (
            <div className="space-y-4">
              <div className="text-xs text-console-400">
                注册表驱动的 Harness 适配器。规划中或未安装的 Harness 严格禁止激活。
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
                {harnesses.map((harness) => {
                  const isPlanned = harness.availability === 'planned';
                  const isReady = harness.availability === 'ready';

                  return (
                    <div
                      key={harness.id}
                      className={`bg-console-900 border rounded-lg p-4 space-y-4 flex flex-col justify-between ${
                        isPlanned
                          ? 'border-amber-900/60 bg-console-950/80 opacity-80'
                          : 'border-console-800'
                      }`}
                    >
                      <div className="space-y-3">
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <div className="flex items-center gap-2">
                              <h4 className="text-sm font-semibold text-console-100">
                                {harness.name}
                              </h4>
                              {harness.version && (
                                <span className="text-[10px] font-mono text-console-400 bg-console-800 px-1 rounded">
                                  v{harness.version}
                                </span>
                              )}
                            </div>
                            <span className="text-[11px] font-mono text-console-500">{harness.id}</span>
                          </div>
                          <HarnessAvailabilityBadge availability={harness.availability} />
                        </div>

                        <p className="text-xs text-console-400 leading-relaxed">
                          {harness.description}
                        </p>

                        {harness.unavailableReason && (
                          <div className="p-2.5 rounded bg-amber-950/40 border border-amber-800/60 text-xs text-amber-300">
                            <span className="font-semibold">接入状态：</span>
                            {harness.unavailableReason}
                          </div>
                        )}

                        <div className="space-y-2 text-xs bg-console-950 p-3 rounded border border-console-850">
                          <div>
                            <div className="text-console-500 text-[11px] mb-1">兼容协议：</div>
                            <div className="flex flex-wrap gap-1">
                              {harness.acceptedProtocols.map((p) => (
                                <span
                                  key={p}
                                  className="px-1.5 py-0.5 rounded bg-console-800 text-sky-300 font-mono text-[10px]"
                                >
                                  {p}
                                </span>
                              ))}
                            </div>
                          </div>

                          <div>
                            <div className="text-console-500 text-[11px] mb-1">能力特性：</div>
                            <div className="flex flex-wrap gap-1">
                              {harness.capabilities.map((c) => (
                                <span
                                  key={c}
                                  className="px-1.5 py-0.5 rounded bg-console-850 border border-console-750 text-console-300 font-mono text-[10px]"
                                >
                                  {c}
                                </span>
                              ))}
                            </div>
                          </div>

                          <div>
                            <div className="text-console-500 text-[11px]">绑定节点: </div>
                            <div className="text-console-300 font-mono text-[11px] mt-0.5">
                              {harness.nodes.length > 0 ? harness.nodes.join(', ') : '暂无节点绑定'}
                            </div>
                          </div>
                        </div>
                      </div>

                      <div className="pt-3 border-t border-console-800 flex items-center justify-between">
                        <span className="text-[11px] text-console-500">
                          {isReady ? '支持配置为主策略' : '规划中，不可激活'}
                        </span>
                        <Button
                          size="sm"
                          variant={isReady ? 'secondary' : 'outline'}
                          disabled={!isReady || !canManageProfiles || !!profileSave.pending}
                          disabledReason={
                            !canManageProfiles
                              ? '无配置权限'
                              : harness.unavailableReason || '当前 Harness 尚未就绪，禁止激活'
                          }
                          onClick={() => openMigrationModal(harness)}
                        >
                          {isReady ? '设为默认执行器' : '尚未接入 (不可用)'}
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* TAB 4: BEHAVIOR POLICY */}
          {activeTab === 'behavior' && behaviorPolicy && (
            <div className="space-y-4">
              <div className="bg-console-900 border border-console-800 rounded-lg p-5 space-y-4">
                <div className="flex items-center justify-between border-b border-console-800 pb-3">
                  <div>
                    <h3 className="text-base font-semibold text-console-100">
                      运行时行为策略与提示词审计
                    </h3>
                    <p className="text-xs text-console-400 mt-0.5">
                      管理系统提示词差异、轮次上限与工具白名单，防止不可预期的行为漂移
                    </p>
                  </div>
                  <Badge variant="accent">v{behaviorPolicy.promptVersion}</Badge>
                </div>

                <div className="space-y-3">
                  <div className="p-3 bg-console-950 rounded border border-console-800 space-y-2 text-xs">
                    <div className="text-console-400 font-medium">版本变动摘要:</div>
                    <div className="text-console-300 font-mono text-[11px]">
                      {behaviorPolicy.promptDiffSummary}
                    </div>
                  </div>

                  <div className="space-y-1.5 text-xs">
                    <div className="text-console-400 font-medium">系统提示词快照:</div>
                    <pre className="p-3 bg-console-950 rounded border border-console-800 font-mono text-[11px] text-console-300 whitespace-pre-wrap leading-relaxed max-h-48 overflow-y-auto">
                      {behaviorPolicy.systemPromptSnapshot}
                    </pre>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs bg-console-950 p-2.5 rounded border border-console-850">
                    <div>
                      <span className="text-console-500 text-[11px]">最大轮次: </span>
                      <span className="font-mono text-console-200">{behaviorPolicy.maxTurnCount} 轮</span>
                    </div>
                    <div>
                      <span className="text-console-500 text-[11px]">超时时间: </span>
                      <span className="font-mono text-console-200">{behaviorPolicy.timeoutSeconds} 秒</span>
                    </div>
                    <div>
                      <span className="text-console-500 text-[11px]">工具白名单: </span>
                      <span className="font-mono text-console-200">{behaviorPolicy.toolExecutionPolicy}</span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          )}
        </>
      )}

      {/* Provider Add/Edit & Discovery Modal */}
      {providerSaveUnknown && !showProviderModal && <div role="status" className="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-console-200 flex flex-wrap items-center gap-3">
        <span>有一项服务商保存结果尚未确认，原草稿仍保留在本页。</span>
        <Button size="sm" onClick={() => setShowProviderModal(true)}>继续核对保存</Button>
      </div>}
      <Modal
        isOpen={showProviderModal}
        onClose={() => { if (!savingProvider) closeProviderModal(); }}
        title={editingProvider ? `编辑服务商: ${editingProvider.label}` : '添加模型服务商与模型发现'}
        maxWidth="2xl"
        footer={
          <>
            <Button variant="ghost" disabled={savingProvider} onClick={closeProviderModal}>
              {providerSaveUnknown ? '稍后核对' : '取消'}
            </Button>
            {providerSaveUnknown && <Button variant="ghost" disabled={savingProvider} onClick={() => handleSaveProvider('retry')}>重试同一保存</Button>}
            <Button
              variant="primary"
              loading={savingProvider}
              disabled={savingProvider}
              onClick={() => handleSaveProvider(providerSaveUnknown ? 'reconcile' : 'save')}
            >
              {providerSaveUnknown ? '核对保存结果' : '保存服务商'}
            </Button>
          </>
        }
      >
        {providerSaveUnknown && <div role="status" className="mb-4 rounded border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-console-200">
          保存结果尚未确认。服务器可能已经保存，请先核对；如仍未查到凭据，可用原编号重试同一保存。核对期间保留原草稿，避免重复创建。
        </div>}
        <fieldset disabled={savingProvider || providerSaveUnknown} className="space-y-4 text-xs min-w-0">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label htmlFor="provider-label" className="block text-console-300 font-medium mb-1">
                服务商名称
              </label>
              <input
                id="provider-label"
                type="text"
                value={providerForm.label}
                onChange={(e) => setProviderForm({ ...providerForm, label: e.target.value })}
                placeholder="如: OpenRouter, Anthropic Direct"
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-100 focus:border-accent focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="provider-protocol" className="block text-console-300 font-medium mb-1">
                协议类型
              </label>
              <select
                id="provider-protocol"
                value={providerForm.protocol}
                onChange={(e) => {
                  const val = e.target.value as ProviderProtocol;
                  invalidateInFlightDiscovery();
                  setProviderForm((prev) => ({ ...prev, protocol: val }));
                }}
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-200 focus:border-accent focus:outline-none"
              >
                <option value="openai_compatible">OpenAI Compatible (如 vLLM, OpenRouter, DeepSeek)</option>
                <option value="anthropic">Anthropic Claude Protocol</option>
                <option value="google_gemini">Google Gemini / Vertex AI</option>
                <option value="custom">自定义网关 (Custom Adapter)</option>
              </select>
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="provider-base-url" className="block text-console-300 font-medium mb-1">
                API Base URL (由同源后端转发)
              </label>
              <input
                id="provider-base-url"
                type="text"
                value={providerForm.baseUrl}
                onChange={(e) => {
                  const val = e.target.value;
                  invalidateInFlightDiscovery();
                  setProviderForm((prev) => ({ ...prev, baseUrl: val }));
                }}
                placeholder="https://api.model-provider.invalid/v1"
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 font-mono text-console-100 focus:border-accent focus:outline-none"
              />
              <span className="text-[10px] text-console-500 mt-0.5 block">
                提示：在 Demo 模式中输入含 &quot;error-401&quot;、&quot;error-429&quot; 或 &quot;error-timeout&quot; 可测试精确异常回显
              </span>
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="provider-website-url" className="block text-console-300 font-medium mb-1">
                官网地址 (可选)
              </label>
              <input
                id="provider-website-url"
                type="text"
                value={providerForm.websiteUrl}
                onChange={(e) => setProviderForm({ ...providerForm, websiteUrl: e.target.value })}
                placeholder="https://model-provider.invalid"
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 font-mono text-console-100 focus:border-accent focus:outline-none"
              />
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="provider-api-key" className="block text-console-300 font-medium mb-1 flex items-center justify-between">
                <span className="flex items-center gap-1.5">
                  <Key className="w-3.5 h-3.5 text-amber-400" />
                  API 密钥 (密码输入框，不在浏览器保存)
                </span>
                <span className="text-[10px] text-console-500">
                  严禁保存在 localStorage
                </span>
              </label>
              <input
                id="provider-api-key"
                type="password"
                value={providerForm.apiKey}
                onChange={(e) => {
                  const val = e.target.value;
                  invalidateInFlightDiscovery();
                  setProviderForm((prev) => ({ ...prev, apiKey: val }));
                }}
                placeholder={editingProvider ? '留空则保持现有凭证引用不变' : '输入密钥'}
                autoComplete="new-password"
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 font-mono text-console-100 focus:border-accent focus:outline-none"
              />
            </div>
          </div>

          {/* Test & Discover Models Action Bar */}
          <div className="p-3 rounded-lg bg-console-950 border border-console-800 space-y-3">
            <div className="flex items-center justify-between">
              <div>
                <span className="font-semibold text-console-200">获取模型列表并验证</span>
                <p className="text-[11px] text-console-400 mt-0.5">
                  测试连通性并获取可用模型，支持实时搜索筛选
                </p>
              </div>
              <Button
                size="sm"
                variant="primary"
                loading={discovering}
                onClick={handleTestAndDiscover}
              >
                <Sparkles className="w-3.5 h-3.5 mr-1" />
                获取可用模型
              </Button>
            </div>

            {/* Error Display (Strictly Typed) */}
            {discoverError && (
              <div className="p-3 rounded bg-rose-950/40 border border-rose-800/80 text-rose-200 space-y-1">
                <div className="flex items-center justify-between">
                  <span className="font-semibold flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5 text-rose-400" />
                    连接失败: [{discoverError.code}]
                  </span>
                  {discoverError.requestId && (
                    <span className="font-mono text-[10px] text-rose-400">
                      ReqID: {discoverError.requestId}
                    </span>
                  )}
                </div>
                <p className="text-xs">{discoverError.message}</p>
                {discoverError.retryAfterSeconds && (
                  <p className="text-[11px] text-amber-300">
                    建议：请等待 {discoverError.retryAfterSeconds} 秒后重试
                  </p>
                )}
                {mode === 'live' && (
                  <p className="text-[10px] text-rose-400 font-mono">
                    生产环境保证：探活失败保持真实错误，严禁回退至模拟数据
                  </p>
                )}
              </div>
            )}

            {/* Discovered Model List & Searchable Selector */}
            {discoverResult && (
              <div className="space-y-3 pt-2 border-t border-console-800">
                <div className="flex items-center justify-between flex-wrap gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-emerald-400 font-semibold flex items-center gap-1">
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      {discoverResult.serverNotice || '获取到可用模型'}
                    </span>
                    <span className="text-console-400 font-mono">
                      (共 {discoverResult.models.length} 个)
                    </span>
                  </div>

                  <span className="text-[10px] text-console-500 font-mono">
                    获取时间: {new Date(discoverResult.observedAt).toLocaleTimeString('zh-CN')}
                  </span>
                </div>

                {discoverResult.models.length > 0 && (
                  <>
                    {/* Model Search Filter Input */}
                    <div className="relative">
                      <label htmlFor="provider-model-search" className="sr-only">按模型名称或 ID 实时过滤</label>
                      <Search className="w-3.5 h-3.5 text-console-400 absolute left-2.5 top-2 pointer-events-none" />
                      <input
                        id="provider-model-search"
                        type="text"
                        value={modelSearchQuery}
                        onChange={(e) => setModelSearchQuery(e.target.value)}
                        placeholder="按模型名称或 ID 实时过滤..."
                        className="w-full bg-console-900 border border-console-700 rounded pl-8 pr-2.5 py-1 text-xs text-console-100 placeholder:text-console-500 focus:border-accent focus:outline-none"
                      />
                    </div>

                    {/* Models List */}
                    <div className="max-h-48 overflow-y-auto space-y-1 pr-1">
                      {filteredDiscoveredModels.length === 0 ? (
                        <div className="p-4 text-center text-xs text-console-500">
                          未检索到匹配的模型。
                        </div>
                      ) : (
                        filteredDiscoveredModels.map((m) => {
                          const isSelected = selectedModelId === m.id;
                          return (
                            <div
                              key={m.id}
                              onClick={() => setSelectedModelId(m.id)}
                              className={`p-2 rounded border flex items-center justify-between gap-2 cursor-pointer transition-colors ${
                                isSelected
                                  ? 'bg-accent/20 border-accent text-content-strong'
                                  : 'bg-console-900 border-console-800 hover:bg-console-850 text-console-200'
                              }`}
                            >
                              <div>
                                <div className="font-semibold text-xs">{m.name}</div>
                                <div className="font-mono text-[10px] text-console-400">{m.id}</div>
                              </div>

                              <div className="flex items-center gap-1.5">
                                {m.capabilities.map((cap) => (
                                  <span
                                    key={cap}
                                    className="px-1 py-0.2 rounded bg-console-950 text-console-400 text-[9px] font-mono"
                                  >
                                    {cap}
                                  </span>
                                ))}
                                {isSelected && (
                                  <Check className="w-4 h-4 text-accent ml-1 shrink-0" />
                                )}
                              </div>
                            </div>
                          );
                        })
                      )}
                    </div>
                  </>
                )}
              </div>
            )}
          </div>

          {/* Manual Model Controls & Fallback (OUTSIDE discoverResult per Review 4 Item 2) */}
          <div className="p-3 rounded-lg bg-console-950 border border-console-800 space-y-2.5">
            <div className="flex items-center justify-between text-xs">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-console-200">手动指定模型</span>
                {selectedModelId && (
                  <span className="font-mono text-[11px] text-emerald-400">
                    已生效选用: {selectedModelId}
                  </span>
                )}
              </div>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setManualModelMode(!manualModelMode)}
              >
                {manualModelMode ? '收起手动输入' : '手动指定模型 ID'}
              </Button>
            </div>

            {selectedModelId && (
              <div className="flex items-center gap-2 pt-0.5">
                <span className="text-[11px] text-console-400">选择状态:</span>
                {discoverResult?.models.some((m) => m.id === selectedModelId) ? (
                  <Badge variant="neutral" size="sm">已从服务商列出</Badge>
                ) : (
                  <Badge variant="warning" size="sm">手动指定 (未验证 / unverified)</Badge>
                )}
              </div>
            )}

            {manualModelMode && (
              <div className="pt-2 border-t border-console-850 space-y-2">
                <label htmlFor="provider-manual-model" className="block text-console-300 font-medium text-xs">
                  手动输入模型 ID (支持探活失败、401/429/超时、未适配或私有部署模型)
                </label>
                <div className="flex items-center gap-2">
                  <input
                    id="provider-manual-model"
                    type="text"
                    value={manualModelId}
                    onChange={(e) => setManualModelId(e.target.value)}
                    placeholder="如: deepseek-ai/DeepSeek-V3 或 custom-model-v1"
                    className="flex-1 bg-console-900 border border-console-700 rounded px-2.5 py-1 text-xs text-console-100 font-mono focus:border-accent focus:outline-none"
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      if (manualModelId.trim()) {
                        setSelectedModelId(manualModelId.trim());
                        addToast({
                          type: 'info',
                          message: `已手动选用未验证模型: ${manualModelId.trim()}`,
                        });
                      }
                    }}
                  >
                    确认选用
                  </Button>
                </div>
                <span className="text-[10px] text-amber-400/90 block">
                  手动输入的模型会标记为未验证；保存策略前仍需通过接口能力与执行器兼容性验证。
                </span>
              </div>
            )}
          </div>

          {/* Target Profile Binder (OUTSIDE discoverResult per Review 4 Item 2 & Item 3) */}
          <div className="p-3 rounded-lg bg-console-950 border border-console-800 space-y-2">
            <label htmlFor="provider-target-profile" className="block text-console-300 font-medium text-xs">
              同时将所选模型绑定到模型策略（保存服务商后自动更新策略）：
            </label>
            <select
              id="provider-target-profile"
              value={targetProfileId}
              disabled={!canManageProfiles || !!profileSave.pending}
              onChange={(e) => setTargetProfileId(e.target.value)}
              className="w-full bg-console-900 border border-console-700 rounded px-2.5 py-1.5 text-xs text-console-200 focus:border-accent focus:outline-none disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <option value="">不更新现有策略（仅保存服务商）</option>
              {profiles.map((prof) => (
                <option key={prof.id} value={prof.id}>
                  策略: {prof.label} (范围: {prof.scope} / 当前模型: {prof.modelId})
                </option>
              ))}
            </select>
            {!canManageProfiles ? (
              <p className="text-[11px] text-amber-400">
                当前用户缺少策略修改权限 (canManageProfiles=false)，禁止绑定策略
              </p>
            ) : targetProfileId && selectedModelId ? (
              <div className="text-[11px] text-emerald-400">
                保存时将自动更新策略 [{profiles.find((p) => p.id === targetProfileId)?.label}] 的模型为 [{selectedModelId}] (仅未来新任务生效)
              </div>
            ) : null}
          </div>
        </fieldset>
        {interfaceValidation && <ModelValidationResult result={interfaceValidation} />}
      </Modal>

      {/* Profile Edit Modal */}
      <Modal
        isOpen={showProfileModal}
        onClose={() => { if (!savingProfile) setShowProfileModal(false); }}
        title={editingProfile ? `调整模型策略: ${editingProfile.label}` : '新增模型策略'}
        maxWidth="lg"
        footer={
          <>
            <Button variant="ghost" disabled={savingProfile} onClick={() => setShowProfileModal(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={savingProfile}
              disabled={savingProfile}
              onClick={handleValidateAndSaveProfile}
            >
              {validatingInterface ? '正在验证接口能力' : '验证并保存策略'}
            </Button>
          </>
        }
      >
        <fieldset disabled={savingProfile} className="space-y-4 text-xs min-w-0">
          <div>
            <label htmlFor="profile-label" className="block text-console-300 font-medium mb-1">策略名称</label>
            <input
              id="profile-label"
              disabled
              title="现有策略名称由服务器管理"
              type="text"
              value={profileForm.label}
              onChange={(e) => setProfileForm({ ...profileForm, label: e.target.value })}
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-100 focus:border-accent focus:outline-none"
            />
          </div>

          <div>
            <label htmlFor="profile-scope" className="block text-console-300 font-medium mb-1">适用范围</label>
            <select
              id="profile-scope"
              disabled
              title="现有策略的权限范围不能更改"
              value={profileForm.scope}
              onChange={(e) =>
                setProfileForm({ ...profileForm, scope: e.target.value as any })
              }
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-200 focus:border-accent focus:outline-none"
            >
              <option value="admin">管理员专属特权策略 (admin)</option>
              <option value="public">公共群聊日常响应策略 (public)</option>
              <option value="project">特定工程深度实验策略 (project)</option>
            </select>
          </div>

          <div>
            <label htmlFor="profile-provider" className="block text-console-300 font-medium mb-1">指定服务商</label>
            <select
              id="profile-provider"
              value={profileForm.providerId}
              onChange={(e) => {
                const newProviderId = e.target.value;
                setProfileForm((prev) => ({
                  ...prev,
                  providerId: newProviderId,
                  // Review 2 point 2: Invalidate old provider model choices on provider change
                  modelId: '',
                }));
              }}
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-200 focus:border-accent focus:outline-none"
            >
              <option value="">请选择服务商</option>
              {providers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label} ({p.protocol})
                </option>
              ))}
            </select>
          </div>

          {/* Model Selection with Discovered dropdown & Manual fallback (Review 2 point 2) */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <label htmlFor="profile-model-input" className="block text-console-300 font-medium">
                目标模型 ID
              </label>
              {profileForm.modelId && (
                activeProviderDiscovered?.models.some((m) => m.id === profileForm.modelId) ? (
                  <Badge variant="neutral" size="sm">已从服务商列出</Badge>
                ) : (
                  <Badge variant="warning" size="sm">手动指定 / 待验证</Badge>
                )
              )}
            </div>

            {/* If provider has discovered models, provide select dropdown */}
            {activeProviderDiscovered && activeProviderDiscovered.models.length > 0 && (
              <div>
                <label htmlFor="profile-model-select" className="sr-only">从已发现模型中选择</label>
                <select
                  id="profile-model-select"
                  value={activeProviderDiscovered.models.some((m) => m.id === profileForm.modelId) ? profileForm.modelId : ''}
                  onChange={(e) => {
                    if (e.target.value) {
                      setProfileForm({ ...profileForm, modelId: e.target.value });
                    }
                  }}
                  className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-xs text-console-200 focus:border-accent focus:outline-none font-mono mb-1.5"
                >
                  <option value="">从已探活发现的模型中选择...</option>
                  {activeProviderDiscovered.models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.name} ({m.id})
                    </option>
                  ))}
                </select>
              </div>
            )}

            <input
              id="profile-model-input"
              type="text"
              value={profileForm.modelId}
              onChange={(e) => setProfileForm({ ...profileForm, modelId: e.target.value })}
              placeholder="如: anthropic/claude-3-7-sonnet 或 deepseek-ai/DeepSeek-V3"
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 font-mono text-console-100 focus:border-accent focus:outline-none"
            />
            <span className="text-[10px] text-console-500 block">
              模型列表仅确认名称；文字、工具与图片能力以下方接口验证结果为准。
            </span>
          </div>

          <div>
            <label htmlFor="profile-harness" className="block text-console-300 font-medium mb-1">绑定执行器 Harness</label>
            <select
              id="profile-harness"
              value={profileForm.harnessId}
              onChange={(e) => setProfileForm({ ...profileForm, harnessId: e.target.value,
                enableReasoning: supportsReasoningOff(e.target.value) ? profileForm.enableReasoning : true,
                reasoningEffort: reasoningOptions(e.target.value).includes(profileForm.reasoningEffort || 'medium') ? profileForm.reasoningEffort : reasoningOptions(e.target.value)[0],
              })}
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-200 focus:border-accent focus:outline-none"
            >
              {harnesses.map((h) => (
                <option
                  key={h.id}
                  value={h.id}
                  disabled={h.availability !== 'ready'}
                >
                  {h.name} {h.availability !== 'ready' ? '(尚未接入/不可选)' : ''}
                </option>
              ))}
            </select>
            <span className="text-[10px] text-console-500 mt-0.5 block">
              注意：尚未接入的 Harness 无法选为主策略
            </span>
          </div>

          <div className="p-3 rounded bg-console-950 border border-console-800 space-y-2">
            <div className="flex items-center justify-between">
              <label htmlFor="profile-reasoning" className="text-console-200 font-medium cursor-pointer">
                开启深度推理 (Reasoning Mode)
              </label>
              <input
                id="profile-reasoning"
                disabled={!supportsReasoningOff(profileForm.harnessId)}
                title={supportsReasoningOff(profileForm.harnessId) ? undefined : '此执行器使用推理等级设置，暂不支持关闭推理'}
                type="checkbox"
                checked={profileForm.enableReasoning}
                onChange={(e) =>
                  setProfileForm({ ...profileForm, enableReasoning: e.target.checked })
                }
                className="rounded bg-console-900 border-console-700 text-accent focus:ring-accent"
              />
            </div>
            {profileForm.enableReasoning && (
              <div className="pt-2 border-t border-console-850 flex items-center justify-between">
                <label htmlFor="profile-reasoning-effort" className="text-console-400">
                  推理思考强度:
                </label>
                <select
                  id="profile-reasoning-effort"
                  value={profileForm.reasoningEffort}
                  onChange={(e) =>
                    setProfileForm({ ...profileForm, reasoningEffort: e.target.value as any })
                  }
                  className="bg-console-900 border border-console-700 rounded px-2 py-1 text-console-200"
                >
                  {reasoningOptions(profileForm.harnessId).map(effort => <option key={effort} value={effort}>{({ low: '低 (Low)', medium: '中 (Medium)', high: '高 (High)', xhigh: '更高 (XHigh)', max: '最大 (Max)', ultra: 'Ultra', off: '关闭' })[effort]}</option>)}
                </select>
              </div>
            )}
          </div>

          {/* Validation Errors & Warnings */}
          {profileValidation && (
            <div
              className={`p-3 rounded border ${
                profileValidation.compatible
                  ? 'bg-emerald-950/30 border-emerald-800/80 text-emerald-200'
                  : 'bg-rose-950/30 border-rose-800/80 text-rose-200'
              }`}
            >
              {profileValidation.compatible ? (
                <div className="flex items-center gap-1.5 text-xs font-semibold text-emerald-300">
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  协议与 Harness 兼容性校验通过
                </div>
              ) : (
                <div className="text-xs space-y-1">
                  <div className="font-semibold text-rose-300 flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5" />
                    存在兼容性问题：
                  </div>
                  {Object.entries(profileValidation.fieldErrors).map(([k, v]) => (
                    <div key={k} className="pl-4 text-[11px]">• {v}</div>
                  ))}
                </div>
              )}
              {profileValidation.warnings.map((w, idx) => (
                <div key={idx} className="mt-1 text-[11px] text-amber-300 flex items-center gap-1">
                  <AlertTriangle className="w-3 h-3" />
                  {w}
                </div>
              ))}
            </div>
          )}
        </fieldset>
        <ModelValidationResult result={interfaceValidation} />
      </Modal>

      <Modal isOpen={!!historyProfile} onClose={() => { if (!savingProfile) closeHistory(); }} title={`历史配置: ${historyProfile?.label || ""}`} maxWidth="xl">
        {historyLoading ? <p className="text-xs text-console-400">正在读取历史配置…</p> : historyError ? <div role="alert" className="space-y-3 text-xs text-rose-300">
          <p>读取配置历史失败：{historyError}</p>
          <Button size="sm" variant="outline" onClick={() => { if (historyProfile) void openHistory(historyProfile); }}>重新读取</Button>
        </div> : profileHistory.length === 0 ? <p className="text-xs text-console-400">尚无历史配置记录；之后的配置变更会保留版本。</p> : <div className="space-y-3">
          <p className="text-xs text-console-400">恢复仅影响新任务，运行中的任务继续使用原配置。</p>
          {profileHistory.map(entry => <div key={entry.version} className="p-3 bg-console-950 rounded border border-console-800 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2"><span className="font-mono text-xs">v{entry.version} · {new Date(entry.updatedAt).toLocaleString("zh-CN")}</span>
              <Button size="sm" variant="outline" disabled={!canManageProfiles || savingProfile || !!profileSave.pending} onClick={() => restoreHistory(entry)}>恢复 v{entry.version}</Button></div>
            <p className="font-mono text-xs text-console-400 break-all">{entry.providerId} / {entry.modelId} / {entry.harnessId}</p>
          </div>)}
        </div>}
      </Modal>

      {/* Harness Session Migration Notice Modal (Review 3 Item 6) */}
      <Modal
        isOpen={!!migrationModalHarness}
        onClose={() => { if (!savingProfile) setMigrationModalHarness(null); }}
        title="更改执行器 Harness 配置"
        maxWidth="md"
        footer={
          <>
            <Button variant="ghost" disabled={savingProfile} onClick={() => setMigrationModalHarness(null)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={savingProfile}
              disabled={!canManageProfiles || savingProfile || !migrationTargetProfileId}
              onClick={handleApplyHarnessMigration}
            >
              校验并保存配置
            </Button>
          </>
        }
      >
        {migrationModalHarness && (
          <div className="space-y-3 text-xs text-console-300">
            <div className="p-3 bg-console-950 rounded border border-console-800 space-y-1">
              <span className="font-semibold text-console-100">
                目标执行器：{migrationModalHarness.name} ({migrationModalHarness.id})
              </span>
              <p className="text-[11px] text-console-400">
                支持协议: {migrationModalHarness.acceptedProtocols.join(', ')}
              </p>
            </div>

            <div>
              <label htmlFor="migration-target-profile" className="block text-console-300 font-medium mb-1">
                选择要更新的目标策略 (Scope):
              </label>
              <select
                id="migration-target-profile"
                disabled={savingProfile}
                value={migrationTargetProfileId}
                onChange={(e) => setMigrationTargetProfileId(e.target.value)}
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-xs text-console-200 focus:border-accent focus:outline-none"
              >
                {profiles.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label} (范围: {p.scope} · 当前 Harness: {p.harnessId})
                  </option>
                ))}
              </select>
            </div>

            <div className="p-2.5 rounded bg-amber-950/40 border border-amber-800/60 text-amber-200">
              <span className="font-semibold">提示：</span>
              更改执行器将向后端持久化提交，仅对未来派发的新任务生效。正在运行的现有 QQ 会话不会发生隐式迁移。
            </div>
          </div>
        )}
        {interfaceValidation && <ModelValidationResult result={interfaceValidation} />}
      </Modal>
    </div>
  );
};
