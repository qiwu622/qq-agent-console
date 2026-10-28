import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useApp } from '../context/AppContext';
import { KnowledgeEntry, KnowledgeKind, KnowledgeScope, KnowledgeSource, KnowledgeSaveReceipt } from '../types/knowledge';
import { useKnowledgeSave } from '../hooks/useKnowledgeSave';
import {
  Search,
  Plus,
  Edit2,
  Trash2,
  Download,
  AlertTriangle,
  Loader2,
  RefreshCw,
} from 'lucide-react';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { Modal } from '../components/Modal';
import { EmptyState } from '../components/EmptyState';
import { ResourceInspector } from '../components/ResourceInspector';

export const KnowledgeView: React.FC = () => {
  const { transport, addToast, bootstrap, mode } = useApp();
  const knowledgeSave = useKnowledgeSave(transport, mode, bootstrap?.instance.id || '');
  const canManageKnowledge = bootstrap?.capabilities.canManageKnowledge ?? false;

  const [entries, setEntries] = useState<KnowledgeEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [pageInfo, setPageInfo] = useState<{ total?: number; hasMore: boolean }>({ hasMore: false });
  const requestRef = useRef(0);
  const mutationRef = useRef(false);
  const [mutation, setMutation] = useState<'save' | 'delete' | null>(null);

  // Filters
  const [searchQuery, setSearchQuery] = useState('');
  const [scopeFilter, setScopeFilter] = useState<string>('all');
  const [kindFilter, setKindFilter] = useState<string>('all');

  // Active selected entries for export
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  // Edit / Create Modal
  const [showEditModal, setShowEditModal] = useState(false);
  const [editingEntry, setEditingEntry] = useState<KnowledgeEntry | null>(null);
  const [entryForm, setEntryForm] = useState<{
    title: string;
    kind: KnowledgeKind;
    scope: KnowledgeScope;
    source: KnowledgeSource;
    owner: string;
    content: string;
    tags: string;
  }>({
    title: '',
    kind: 'instruction',
    scope: 'global',
    source: 'manual',
    owner: '管理员',
    content: '',
    tags: '',
  });

  // Version Conflict Simulator Modal
  const [conflictSimulate, setConflictSimulate] = useState(false);
  const [conflictError, setConflictError] = useState<string | null>(null);

  // Deliberate Delete Modal
  const [deletingEntry, setDeletingEntry] = useState<KnowledgeEntry | null>(null);
  const [deleteConfirmationText, setDeleteConfirmationText] = useState('');

  const loadKnowledge = useCallback(async () => {
    const request = ++requestRef.current;
    setLoading(true);
    setError(null);
    try {
      const list = await transport.getKnowledgeList(
        searchQuery.trim() || undefined,
        scopeFilter === 'all' ? undefined : scopeFilter,
        kindFilter === 'all' ? undefined : kindFilter
      );
      if (request !== requestRef.current) return;
      setEntries(list.items);
      setPageInfo({ total: list.total, hasMore: list.hasMore });
      setSelectedIds(previous => previous.filter(id => list.items.some(item => item.id === id)));
    } catch (err: any) {
      if (request === requestRef.current) setError(err.message || '加载记忆与资料库失败');
    } finally {
      if (request === requestRef.current) setLoading(false);
    }
  }, [transport, searchQuery, scopeFilter, kindFilter]);

  useEffect(() => {
    setLoading(true);
    const timer = setTimeout(() => { void loadKnowledge(); }, 250);
    return () => { clearTimeout(timer); requestRef.current++; };
  }, [loadKnowledge]);
  const reloadRef = useRef(loadKnowledge);
  reloadRef.current = loadKnowledge;

  const openCreateModal = () => {
    if (mutationRef.current || knowledgeSave.pending) return;
    setEditingEntry(null);
    setConflictError(null);
    setConflictSimulate(false);
    setEntryForm({
      title: '',
      kind: 'instruction',
      scope: 'global',
      source: 'manual',
      owner: '管理员',
      content: '',
      tags: '新规范, 指引',
    });
    setShowEditModal(true);
  };

  const openEditModal = (entry: KnowledgeEntry) => {
    if (mutationRef.current || knowledgeSave.pending) return;
    setEditingEntry(entry);
    setConflictError(null);
    setConflictSimulate(false);
    setEntryForm({
      title: entry.title,
      kind: entry.kind,
      scope: entry.scope,
      source: entry.source,
      owner: entry.owner,
      content: entry.content,
      tags: entry.tags.join(', '),
    });
    setShowEditModal(true);
  };

  const finishKnowledgeSave = async (result: KnowledgeSaveReceipt | null) => {
    setShowEditModal(false);
    setDeletingEntry(null);
    setDeleteConfirmationText('');
    if (!result) return;
    const changedLater = result.currentVersion !== (result.deleted ? null : result.version);
    addToast({ type: changedLater ? 'info' : 'success', message: changedLater
      ? '原资料操作已确认；此后记录有变更，请以刷新后的列表为准'
      : result.deleted ? '资料删除已确认，版本历史仍然保留' : `资料保存已确认（v${result.version}）` });
    await reloadRef.current();
  };

  const recoverKnowledge = async (action: 'read' | 'retry') => {
    if (mutationRef.current || knowledgeSave.busy || (action === 'retry' && !canManageKnowledge)) return;
    const result = await knowledgeSave.recover(action);
    if (result) await finishKnowledgeSave(result);
  };

  const handleSaveEntry = async () => {
    if (mutationRef.current || knowledgeSave.pending) return;
    if (!canManageKnowledge) {
      addToast({ type: 'error', message: '当前权限不足或未连接后端，无法修改知识资料' });
      return;
    }
    if (!entryForm.title.trim() || !entryForm.content.trim()) {
      addToast({ type: 'warn', message: '请填写资料标题与内容' });
      return;
    }

    const tagsArray = entryForm.tags
      .split(/[,，\s]+/)
      .map((t) => t.trim())
      .filter(Boolean);

    mutationRef.current = true;
    setMutation('save');
    try {
      const patch = { title: entryForm.title, kind: entryForm.kind, scope: entryForm.scope,
        source: entryForm.source, owner: entryForm.owner, content: entryForm.content, tags: tagsArray };
      if (editingEntry) {
        // If conflict simulator is checked, deliberately submit expectedVersion - 1
        const versionToSend = conflictSimulate
          ? editingEntry.version - 1
          : editingEntry.version;

        await finishKnowledgeSave(await knowledgeSave.save({ operation: 'update', id: editingEntry.id,
          expectedVersion: versionToSend, patch }, entryForm.title));
      } else {
        await finishKnowledgeSave(await knowledgeSave.save({ operation: 'create', patch }, entryForm.title));
      }
    } catch (err: any) {
      if (err.code === 'VERSION_CONFLICT') {
        setConflictError(err.message);
      }
      addToast({
        type: 'error',
        message: err.message || '保存知识资料失败',
      });
    } finally {
      mutationRef.current = false;
      setMutation(null);
    }
  };

  const handleDeleteEntry = async () => {
    if (!deletingEntry || mutationRef.current || knowledgeSave.pending || deleteConfirmationText !== deletingEntry.id) return;
    if (!canManageKnowledge) {
      addToast({ type: 'error', message: '无删除知识条目权限' });
      return;
    }

    mutationRef.current = true;
    setMutation('delete');
    try {
      await finishKnowledgeSave(await knowledgeSave.save({ operation: 'delete', id: deletingEntry.id,
        expectedVersion: deletingEntry.version }, deletingEntry.title));
    } catch (err: any) {
      addToast({
        type: 'error',
        message: err.message || '删除知识条目失败',
      });
    } finally {
      mutationRef.current = false;
      setMutation(null);
    }
  };

  const handleExportSelected = () => {
    if (selectedIds.length === 0 || loading || error) return;
    const selectedEntries = entries.filter((e) => selectedIds.includes(e.id));
    if (!selectedEntries.length) return;
    const jsonStr = JSON.stringify(selectedEntries, null, 2);
    const blob = new Blob([jsonStr], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `knowledge-export-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
    addToast({
      type: 'info',
      message: `已导出 ${selectedEntries.length} 条知识资料快照`,
    });
  };

  const toggleSelectAll = () => {
    if (entries.every(entry => selectedIds.includes(entry.id))) {
      setSelectedIds([]);
    } else {
      setSelectedIds(entries.map((e) => e.id));
    }
  };

  const toggleSelectOne = (id: string) => {
    if (selectedIds.includes(id)) {
      setSelectedIds(selectedIds.filter((x) => x !== id));
    } else {
      setSelectedIds([...selectedIds, id]);
    }
  };

  return (
    <div className="space-y-4 pb-12" data-testid="knowledge-container">
      <ResourceInspector />
      {/* Header & Controls */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-console-800 pb-4">
        <div>
          <h2 className="text-xl font-semibold text-console-100 tracking-tight">
            知识与记忆库
          </h2>
          <p className="text-xs text-console-400 mt-0.5">
            审查和管理 Agent 挂载的团队知识规范、接口规约、并发版本控制与导出快照
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" disabled={loading || !!mutation} onClick={loadKnowledge}>
            <RefreshCw className="w-3.5 h-3.5" />刷新资料
          </Button>
          {selectedIds.length > 0 && (
            <Button size="sm" variant="outline" disabled={loading || !!error} onClick={handleExportSelected}>
              <Download className="w-3.5 h-3.5 mr-1" />
              导出所选 ({selectedIds.length})
            </Button>
          )}

          <Button
            size="sm"
            variant="primary"
            disabled={!canManageKnowledge || !!mutation || !!knowledgeSave.pending}
            disabledReason="无资料库管理权限或后端未连接"
            onClick={openCreateModal}
          >
            <Plus className="w-3.5 h-3.5 mr-1" />
            新增资料条目
          </Button>
        </div>
      </div>

      {knowledgeSave.pending && <div data-testid="knowledge-save-recovery" role="status" className="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-console-200 space-y-2 break-words">
        <p className="font-semibold">待核对资料操作：{knowledgeSave.pending.label}</p>
        <p>{knowledgeSave.busy ? '正在核对资料操作，请稍候…' : knowledgeSave.error}</p>
        <p className="text-console-400">刷新后仅保留操作编号，不保存资料正文，也不会自动重发。结束本地核对不会撤销已经提交的操作。</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={knowledgeSave.busy || !!mutation} onClick={() => void recoverKnowledge('read')}>核对资料操作结果</Button>
          <Button size="sm" variant="outline" disabled={!canManageKnowledge || knowledgeSave.busy || !!mutation || !knowledgeSave.canRetry} onClick={() => void recoverKnowledge('retry')}>重试原资料操作</Button>
          <Button size="sm" variant="ghost" disabled={knowledgeSave.busy || !!mutation} onClick={() => { knowledgeSave.dismiss(); void loadKnowledge(); }}>结束本地核对</Button>
        </div>
      </div>}

      {/* Filter Bar */}
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 bg-console-900 p-3 rounded-lg border border-console-800">
        <div className="sm:col-span-2 relative">
          <label htmlFor="knowledge-search-query" className="sr-only">搜索知识库</label>
          <Search className="w-4 h-4 text-console-400 absolute left-2.5 top-2.5 pointer-events-none" />
          <input
            id="knowledge-search-query"
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="搜索资料 ID、标题、内容或标签..."
            className="w-full bg-console-950 border border-console-700 rounded pl-8 pr-2.5 py-1.5 text-xs text-console-100 placeholder:text-console-500 focus:border-accent focus:outline-none"
          />
        </div>

        <div>
          <label htmlFor="knowledge-scope-filter" className="sr-only">适用范围过滤</label>
          <select
            id="knowledge-scope-filter"
            value={scopeFilter}
            onChange={(e) => setScopeFilter(e.target.value)}
            className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-xs text-console-200 focus:border-accent focus:outline-none"
          >
            <option value="all">全部适用范围 (Scope)</option>
            <option value="global">全局生效 (global)</option>
            <option value="group_specific">特定群组专属 (group_specific)</option>
            <option value="task_template">任务模板约束 (task_template)</option>
          </select>
        </div>

        <div>
          <label htmlFor="knowledge-kind-filter" className="sr-only">资料类型过滤</label>
          <select
            id="knowledge-kind-filter"
            value={kindFilter}
            onChange={(e) => setKindFilter(e.target.value)}
            className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-xs text-console-200 focus:border-accent focus:outline-none"
          >
            <option value="all">全部资料类型 (Kind)</option>
            <option value="instruction">操作规程 (instruction)</option>
            <option value="api_spec">接口契约 (api_spec)</option>
            <option value="project_context">工程上下文 (project_context)</option>
            <option value="snippet">代码片段 (snippet)</option>
          </select>
        </div>
      </div>

      {/* Content Table / Cards */}
      {!loading && !error && <div className="text-xs text-console-400 space-y-1" role="status">
        <p>已显示 {entries.length} 条{pageInfo.total == null ? '' : `，匹配 ${pageInfo.total} 条`}；导出仅包含当前列表中勾选的条目。</p>
        {pageInfo.hasMore && <p className="text-amber-400">还有更早的匹配资料未显示，请按 ID、关键词或范围缩小筛选。</p>}
      </div>}
      {loading ? (
        <div className="p-12 text-center">
          <Loader2 className="w-6 h-6 animate-spin text-accent mx-auto mb-2" />
          <p className="text-xs text-console-400">检索记忆索引中...</p>
        </div>
      ) : error ? (
        <EmptyState
          isError
          title="无法加载知识资料"
          description={error}
          actionLabel="重试"
          onAction={loadKnowledge}
        />
      ) : entries.length === 0 ? (
        <EmptyState
          title="未查询到相关资料条目"
          description="可尝试更改搜索词或新建一条工程知识规范"
          actionLabel="新建条目"
          onAction={openCreateModal}
        />
      ) : (
        <>
          {/* Mobile Cards (Review 3 Item 5: responsive compact cards) */}
          <div className="block md:hidden space-y-3">
            {entries.map((item) => {
              const isChecked = selectedIds.includes(item.id);
              return (
                <div
                  key={item.id}
                  className={`bg-console-900 border rounded-lg p-3.5 space-y-2.5 transition-colors ${
                    isChecked ? 'border-accent bg-accent/5' : 'border-console-800'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={isChecked}
                        onChange={() => toggleSelectOne(item.id)}
                        aria-label={`选择条目 ${item.title}`}
                        className="rounded bg-console-900 border-console-700 text-accent focus:ring-accent"
                      />
                      <div>
                        <h4 className="font-semibold text-xs text-console-100">{item.title}</h4>
                        <div className="text-[10px] text-console-500 font-mono">ID: {item.id}</div>
                      </div>
                    </div>
                    <div className="flex items-center gap-1 font-mono text-xs">
                      <span className="text-sky-400 font-semibold">v{item.version}</span>
                    </div>
                  </div>

                  <p className="text-console-300 text-[11px] line-clamp-2 leading-relaxed">
                    {item.content}
                  </p>

                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    <Badge variant="neutral" size="sm">{item.kind}</Badge>
                    <Badge variant="info" size="sm">{item.scope}</Badge>
                    <span className="text-[10px] text-console-400">· {item.owner}</span>
                  </div>

                  <div className="flex items-center justify-between pt-2 border-t border-console-850">
                    <div className="flex flex-wrap gap-1 max-w-[200px]">
                      {item.tags.map((tag) => (
                        <span
                          key={tag}
                          className="px-1.5 py-0.2 rounded bg-console-800 text-console-400 text-[9px]"
                        >
                          #{tag}
                        </span>
                      ))}
                    </div>

                    <div className="flex items-center gap-1">
                      <button
                        disabled={!canManageKnowledge || !!mutation || !!knowledgeSave.pending}
                        onClick={() => openEditModal(item)}
                        aria-label={`编辑条目 ${item.title}`}
                        className="p-1 text-console-400 hover:text-content-strong rounded hover:bg-console-750 disabled:opacity-40 disabled:cursor-not-allowed"
                        title={canManageKnowledge ? "编辑与版本审查" : "无资料修改权限"}
                      >
                        <Edit2 className="w-3.5 h-3.5" />
                      </button>
                      <button
                        disabled={!canManageKnowledge || !!mutation || !!knowledgeSave.pending}
                        onClick={() => {
                          setDeletingEntry(item);
                          setDeleteConfirmationText('');
                        }}
                        aria-label={`删除条目 ${item.title}`}
                        className="p-1 text-rose-400 hover:text-rose-200 rounded hover:bg-rose-950/50 disabled:opacity-40 disabled:cursor-not-allowed"
                        title={canManageKnowledge ? "谨慎范围删除" : "无资料删除权限"}
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Desktop Table (Review 3 Item 5: wide readable columns) */}
          <div className="hidden md:block border border-console-800 rounded-lg overflow-hidden bg-console-900">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs text-console-200 divide-y divide-console-800">
                <thead className="bg-console-950 text-console-400 font-mono uppercase text-[11px]">
                  <tr>
                    <th className="px-4 py-3 w-10">
                      <input
                        type="checkbox"
                        checked={entries.length > 0 && entries.every(entry => selectedIds.includes(entry.id))}
                        onChange={toggleSelectAll}
                        aria-label="全选所有条目"
                        className="rounded bg-console-900 border-console-700 text-accent focus:ring-accent"
                      />
                    </th>
                    <th className="px-4 py-3 min-w-[240px]">条目 ID / 标题</th>
                    <th className="px-4 py-3 w-32">分类 / 范围</th>
                    <th className="px-4 py-3 w-32">来源 / 归属人</th>
                    <th className="px-4 py-3 w-28">版本与更新</th>
                    <th className="px-4 py-3 w-40">标签</th>
                    <th className="px-4 py-3 w-20 text-right">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-console-850">
                  {entries.map((item) => {
                    const isChecked = selectedIds.includes(item.id);
                    return (
                      <tr
                        key={item.id}
                        className={`hover:bg-console-850/60 transition-colors ${
                          isChecked ? 'bg-accent/5' : ''
                        }`}
                      >
                        <td className="px-4 py-3.5">
                          <input
                            type="checkbox"
                            checked={isChecked}
                            onChange={() => toggleSelectOne(item.id)}
                            aria-label={`选择条目 ${item.title}`}
                            className="rounded bg-console-900 border-console-700 text-accent focus:ring-accent"
                          />
                        </td>

                        <td className="px-4 py-3.5">
                          <div className="font-semibold text-console-100 flex items-center gap-1.5">
                            {item.title}
                          </div>
                          <p className="text-console-400 text-[11px] line-clamp-2 mt-1 leading-relaxed">
                            {item.content}
                          </p>
                          <span className="font-mono text-[10px] text-console-500 mt-1 block">
                            ID: {item.id}
                          </span>
                        </td>

                        <td className="px-4 py-3.5 whitespace-nowrap">
                          <div className="flex flex-col gap-1">
                            <Badge variant="neutral" size="sm">{item.kind}</Badge>
                            <Badge variant="info" size="sm">{item.scope}</Badge>
                          </div>
                        </td>

                        <td className="px-4 py-3.5 whitespace-nowrap">
                          <div className="text-console-200">{item.owner}</div>
                          <div className="text-[11px] text-console-500 font-mono">
                            来源: {item.source}
                          </div>
                        </td>

                        <td className="px-4 py-3.5 whitespace-nowrap font-mono">
                          <div className="text-sky-400 font-semibold">v{item.version}</div>
                          <div className="text-[10px] text-console-500">
                            {new Date(item.updatedAt).toLocaleDateString('zh-CN')}
                          </div>
                        </td>

                        <td className="px-4 py-3.5">
                          <div className="flex flex-wrap gap-1">
                            {item.tags.map((tag) => (
                              <span
                                key={tag}
                                className="px-1.5 py-0.2 rounded bg-console-800 text-console-300 text-[10px]"
                              >
                                #{tag}
                              </span>
                            ))}
                          </div>
                        </td>

                        <td className="px-4 py-3.5 text-right whitespace-nowrap">
                          <div className="flex items-center justify-end gap-1">
                            <button
                              disabled={!canManageKnowledge || !!mutation || !!knowledgeSave.pending}
                              onClick={() => openEditModal(item)}
                              aria-label={`编辑条目 ${item.title}`}
                              className="p-1.5 text-console-400 hover:text-content-strong rounded hover:bg-console-750 disabled:opacity-40 disabled:cursor-not-allowed"
                              title={canManageKnowledge ? "编辑与版本审查" : "无资料修改权限"}
                            >
                              <Edit2 className="w-4 h-4" />
                            </button>
                            <button
                              disabled={!canManageKnowledge || !!mutation || !!knowledgeSave.pending}
                              onClick={() => {
                                setDeletingEntry(item);
                                setDeleteConfirmationText('');
                              }}
                              aria-label={`删除条目 ${item.title}`}
                              className="p-1.5 text-rose-400 hover:text-rose-200 rounded hover:bg-rose-950/50 disabled:opacity-40 disabled:cursor-not-allowed"
                              title={canManageKnowledge ? "谨慎范围删除" : "无资料删除权限"}
                            >
                              <Trash2 className="w-4 h-4" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {/* Edit & Create Modal with Version Conflict Simulation (Review 3 Item 2: Labels bound to inputs) */}
      <Modal
        isOpen={showEditModal}
        onClose={() => { if (!mutationRef.current) setShowEditModal(false); }}
        title={editingEntry ? `编辑资料规范: ${editingEntry.title} (当前 v${editingEntry.version})` : '登记新记忆资料规范'}
        maxWidth="xl"
        footer={
          <>
            <Button variant="ghost" disabled={!!mutation} onClick={() => setShowEditModal(false)}>
              取消
            </Button>
            <Button variant="primary" loading={mutation === 'save'} disabled={!!mutation || !canManageKnowledge} onClick={handleSaveEntry}>
              保存资料版本
            </Button>
          </>
        }
      >
        <fieldset disabled={!!mutation} className="space-y-4 text-xs min-w-0">
          {/* Conflict Error Banner (Mandatory 409 conflict display) */}
          {conflictError && (
            <div className="p-3 rounded bg-rose-950/50 border border-rose-800 text-rose-200 space-y-1">
              <div className="flex items-center gap-1.5 font-semibold text-rose-300">
                <AlertTriangle className="w-4 h-4 text-rose-400" />
                409 版本并发冲突警告 (Version Conflict Detected)
              </div>
              <p className="text-[11px] leading-relaxed">{conflictError}</p>
              <p className="text-[10px] text-rose-400 font-mono">
                排查建议：其他操作员已在后台更新此条目。请复制当前改动，取消并重新打开以获取最新底稿。
              </p>
            </div>
          )}

          <div>
            <label htmlFor="knowledge-title" className="block text-console-300 font-medium mb-1">
              资料标题
            </label>
            <input
              id="knowledge-title"
              type="text"
              value={entryForm.title}
              onChange={(e) => setEntryForm({ ...entryForm, title: e.target.value })}
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-100 focus:border-accent focus:outline-none"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label htmlFor="knowledge-kind" className="block text-console-300 font-medium mb-1">
                资料类型 (Kind)
              </label>
              <select
                id="knowledge-kind"
                value={entryForm.kind}
                onChange={(e) =>
                  setEntryForm({ ...entryForm, kind: e.target.value as KnowledgeKind })
                }
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-200 focus:border-accent focus:outline-none"
              >
                <option value="instruction">操作规程 (instruction)</option>
                <option value="api_spec">接口契约 (api_spec)</option>
                <option value="project_context">工程上下文 (project_context)</option>
                <option value="snippet">代码片段 (snippet)</option>
              </select>
            </div>

            <div>
              <label htmlFor="knowledge-scope" className="block text-console-300 font-medium mb-1">
                生效范围 (Scope)
              </label>
              <select
                id="knowledge-scope"
                value={entryForm.scope}
                disabled={mode === 'live'}
                onChange={(e) =>
                  setEntryForm({ ...entryForm, scope: e.target.value as KnowledgeScope })
                }
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-200 focus:border-accent focus:outline-none"
              >
                <option value="global">全局生效 (global)</option>
                <option value="group_specific">群组专属 (group_specific)</option>
                <option value="task_template">任务模板约束 (task_template)</option>
              </select>
              {mode === 'live' && <p className="text-[10px] text-console-500 mt-1">{editingEntry ? '保留原资料所属范围。' : '新资料保存到面板资料库，不自动注入群聊。'}</p>}
            </div>

            <div>
              <label htmlFor="knowledge-owner" className="block text-console-300 font-medium mb-1">
                归属责任人
              </label>
              <input
                id="knowledge-owner"
                type="text"
                value={entryForm.owner}
                readOnly={mode === 'live'}
                onChange={(e) => setEntryForm({ ...entryForm, owner: e.target.value })}
                className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-100 focus:border-accent focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label htmlFor="knowledge-content" className="block text-console-300 font-medium mb-1">
              资料内容正文 (Markdown / 约束规则)
            </label>
            <textarea
              id="knowledge-content"
              value={entryForm.content}
              onChange={(e) => setEntryForm({ ...entryForm, content: e.target.value })}
              rows={6}
              className="w-full bg-console-950 border border-console-700 rounded p-2.5 font-mono text-console-100 leading-relaxed focus:border-accent focus:outline-none"
            />
          </div>

          <div>
            <label htmlFor="knowledge-tags" className="block text-console-300 font-medium mb-1">
              标签列表 (用逗号分隔)
            </label>
            <input
              id="knowledge-tags"
              type="text"
              value={entryForm.tags}
              onChange={(e) => setEntryForm({ ...entryForm, tags: e.target.value })}
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-100 focus:border-accent focus:outline-none"
            />
          </div>

          {/* Test 409 Conflict Simulation Checkbox */}
          {editingEntry && mode === 'demo' && (
            <div className="p-2.5 rounded bg-console-950 border border-console-800 flex items-center justify-between">
              <label htmlFor="knowledge-conflict-simulate" className="cursor-pointer">
                <span className="text-amber-400 font-medium block">仿真测试：故意模拟 409 版本冲突</span>
                <span className="text-[10px] text-console-500 block">
                  勾选后将携带过旧版本号提交，用于验收冲突阻断与保护交互
                </span>
              </label>
              <input
                id="knowledge-conflict-simulate"
                type="checkbox"
                checked={conflictSimulate}
                onChange={(e) => setConflictSimulate(e.target.checked)}
                className="rounded bg-console-900 border-console-700 text-amber-500 focus:ring-amber-500"
              />
            </div>
          )}
        </fieldset>
      </Modal>

      {/* Deliberate Deletion Modal with Confirm Step */}
      <Modal
        isOpen={!!deletingEntry}
        onClose={() => { if (!mutationRef.current) setDeletingEntry(null); }}
        title="谨慎删除知识条目确认"
        maxWidth="md"
        footer={
          <>
            <Button variant="ghost" disabled={!!mutation} onClick={() => setDeletingEntry(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              disabled={!!mutation || !canManageKnowledge || deleteConfirmationText !== deletingEntry?.id}
              loading={mutation === 'delete'}
              onClick={handleDeleteEntry}
            >
              彻底执行删除
            </Button>
          </>
        }
      >
        {deletingEntry && (
          <div className="space-y-3 text-xs">
            <div className="p-3 bg-rose-950/30 border border-rose-900/60 rounded text-rose-200">
              <span className="font-semibold block mb-1">
                高危操作：条目删除将直接剔除代理检索上下文！
              </span>
              目标条目：<span className="font-bold">{deletingEntry.title}</span> (v{deletingEntry.version})
            </div>

            <p className="text-console-300">
              为防止误操作，请在下方文本框中完整输入待删除的条目 ID 以确认操作范围：
            </p>

            <div className="p-2 bg-console-950 rounded font-mono text-center text-sky-400 font-bold select-all">
              {deletingEntry.id}
            </div>

            <label htmlFor="delete-confirm-input" className="sr-only">输入条目 ID 确认删除</label>
            <input
              id="delete-confirm-input"
              type="text"
              disabled={!!mutation}
              value={deleteConfirmationText}
              onChange={(e) => setDeleteConfirmationText(e.target.value)}
              placeholder={`在此输入 ${deletingEntry.id}`}
              className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-console-100 font-mono focus:border-rose-500 focus:outline-none"
            />
          </div>
        )}
      </Modal>
    </div>
  );
};
