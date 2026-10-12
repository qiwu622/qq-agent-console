import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useApp } from '../context/AppContext';
import { Task, TaskFilter, TaskAttachment } from '../types/task';
import {
  Search,
  FileCode,
  Image as ImageIcon,
  Send,
  StopCircle,
  ThumbsUp,
  RefreshCw,
  ChevronRight,
  Loader2,
  FileText,
} from 'lucide-react';
import {
  Badge,
  ExecutionStatusBadge,
  ResultStatusBadge,
  DeliveryStatusBadge,
} from '../components/Badge';
import { Button } from '../components/Button';
import { Modal, Drawer } from '../components/Modal';
import { EmptyState } from '../components/EmptyState';
import { TaskTiming } from '../components/TaskTiming';
import { useVisiblePolling } from '../hooks/useVisiblePolling';

export const TasksView: React.FC = () => {
  const {
    transport,
    selectedTaskId,
    setSelectedTaskId,
    taskFilter,
    setTaskFilter,
    taskOperations,
    setTaskOperation,
    addToast,
    bootstrap,
  } = useApp();

  const [tasks, setTasks] = useState<Task[]>([]);
  const [hasMoreTasks, setHasMoreTasks] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState(false);
  const [detailRefreshError, setDetailRefreshError] = useState(false);
  const [lastRefreshedAt, setLastRefreshedAt] = useState<string | null>(null);

  // Active selected task for detail modal/drawer
  const [activeTask, setActiveTask] = useState<Task | null>(null);
  const activeTaskIdRef = useRef<string | null>(null);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Supplement input modal
  const [showSupplementModal, setShowSupplementModal] = useState(false);
  const [supplementText, setSupplementText] = useState('');

  // Image viewer modal for 4-image preview
  const [previewImage, setPreviewImage] = useState<TaskAttachment | null>(null);

  // Local filter controls
  const [filterQuery, setFilterQuery] = useState(taskFilter.query || '');
  const [statusFilter, setStatusFilter] = useState<string>(taskFilter.executionStatus || 'all');
  const [deliveryFilter, setDeliveryFilter] = useState<string>(taskFilter.deliveryStatus || 'all');
  const listRequestRef = useRef(0);
  const detailRequestRef = useRef(0);

  useEffect(() => {
    setFilterQuery(taskFilter.query || '');
    setStatusFilter(taskFilter.executionStatus || 'all');
    setDeliveryFilter(taskFilter.deliveryStatus || 'all');
  }, [taskFilter]);

  const canMutate = bootstrap?.capabilities.canMutateTasks ?? false;

  const loadTasks = useCallback(async (background = false) => {
    const request = ++listRequestRef.current;
    if (!background) { setLoading(true); setError(null); }
    try {
      const filter: TaskFilter = {
        taskGroup: taskFilter.taskGroup,
        query: filterQuery.trim() || undefined,
        executionStatus: statusFilter === 'all' ? undefined : (statusFilter as any),
        deliveryStatus: deliveryFilter === 'all' ? undefined : (deliveryFilter as any),
      };
      const list = await transport.getTaskList(filter);
      if (request === listRequestRef.current) {
        setTasks(list.items); setHasMoreTasks(list.hasMore); setRefreshError(false); setError(null);
        setLastRefreshedAt(new Date().toISOString());
      }
    } catch (err: any) {
      if (request === listRequestRef.current) {
        if (background) setRefreshError(true);
        else setError(err.message || '加载任务列表失败');
      }
    } finally {
      if (request === listRequestRef.current) setLoading(false);
    }
  }, [transport, filterQuery, statusFilter, deliveryFilter, taskFilter.taskGroup]);

  useEffect(() => {
    loadTasks();
  }, [loadTasks]);

  const handleSelectTask = useCallback(async (id: string) => {
    const request = ++detailRequestRef.current;
    activeTaskIdRef.current = id;
    setDetailRefreshError(false);
    try {
      const task = await transport.getTask(id);
      if (activeTaskIdRef.current === id && request === detailRequestRef.current) {
        setActiveTask(task);
        setSelectedTaskId(id);
      }
    } catch (err: any) {
      if (activeTaskIdRef.current !== id || request !== detailRequestRef.current) return;
      addToast({
        type: 'error',
        message: err.message || '获取任务详情失败',
      });
    }
  }, [transport, setSelectedTaskId, addToast]);

  useVisiblePolling(async () => {
    const id = activeTask?.id === activeTaskIdRef.current ? activeTask?.id : null;
    const request = id ? ++detailRequestRef.current : detailRequestRef.current;
    await Promise.all([
      loadTasks(true),
      id ? transport.getTask(id).then(task => {
        if (activeTaskIdRef.current === id && request === detailRequestRef.current) {
          setActiveTask(task); setDetailRefreshError(false);
        }
      }).catch(() => {
        if (activeTaskIdRef.current === id && request === detailRequestRef.current) setDetailRefreshError(true);
      }) : Promise.resolve(),
    ]);
  }, !loading);

  // Sync selectedTaskId from context if available
  useEffect(() => {
    if (!selectedTaskId) {
      setActiveTask(null);
      activeTaskIdRef.current = null;
      return;
    }
    if (selectedTaskId && (!activeTask || activeTask.id !== selectedTaskId)) {
      handleSelectTask(selectedTaskId);
    }
  }, [selectedTaskId, activeTask, handleSelectTask]);

  // Cleanup polling timer on unmount
  useEffect(() => {
    return () => {
      listRequestRef.current += 1;
      detailRequestRef.current += 1;
      activeTaskIdRef.current = null;
      if (pollTimerRef.current) {
        clearTimeout(pollTimerRef.current);
      }
    };
  }, []);

  const closeTaskDetail = () => {
    setActiveTask(null);
    activeTaskIdRef.current = null;
    setSelectedTaskId(null);
    setDetailRefreshError(false);
  };

  // Reconcile/Poll operation with bounded retry (Review 2 & 3)
  const pollOperationStatus = useCallback(
    (taskId: string, opId: string, retryCount = 0) => {
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);

      pollTimerRef.current = setTimeout(async () => {
        try {
          const updatedOp = await transport.getOperation(opId);
          const existingOp = taskOperations[taskId];
          const preservedRequestId = existingOp?.requestId || opId;

          setTaskOperation(taskId, {
            opId,
            requestId: preservedRequestId,
            action: updatedOp.actionType,
            status: updatedOp.status,
            message: updatedOp.message,
            timestamp: new Date().toISOString(),
          });

          if (updatedOp.status === 'confirmed') {
            addToast({
              type: 'success',
              message: `操作已确认生效：${updatedOp.message}`,
            });
            if (activeTaskIdRef.current === taskId) {
              const refreshed = await transport.getTask(taskId);
              if (activeTaskIdRef.current === taskId) {
                setActiveTask(refreshed);
              }
            }
            await loadTasks();
          } else if (updatedOp.status === 'rejected') {
            addToast({
              type: 'error',
              message: `操作被执行器拒绝：${updatedOp.message}`,
            });
          } else if (updatedOp.status === 'pending' && retryCount < 3) {
            pollOperationStatus(taskId, opId, retryCount + 1);
          } else if (updatedOp.status === 'unknown' || retryCount >= 3) {
            addToast({
              type: 'warn',
              message: '操作确认状态暂时未知，已保持挂起保护，严禁重复提交副作用',
            });
          }
        } catch {
          const existingOp = taskOperations[taskId];
          const preservedRequestId = existingOp?.requestId || opId;
          setTaskOperation(taskId, {
            opId,
            requestId: preservedRequestId,
            action: 'unknown',
            status: 'unknown',
            message: '网络超时或回执不可达，状态保持未知保护',
            timestamp: new Date().toISOString(),
          });
        }
      }, 900);
    },
    [transport, addToast, loadTasks, setTaskOperation, taskOperations]
  );

  // Execute task actions via typed Operation request pattern (Review 2 & 3)
  const handleAction = async (action: 'stop' | 'approve' | 'reconcile' | 'supplement', payloadText?: string) => {
    if (!activeTask) return;
    const targetTaskId = activeTask.id;

    // Check if there is already an uncertain/pending operation on this task
    const currentOp = taskOperations[targetTaskId];
    if (currentOp && (currentOp.status === 'pending' || currentOp.status === 'unknown') && action !== 'reconcile') {
      addToast({
        type: 'warn',
        message: `任务正在处理操作 [${currentOp.opId}]，为防副作用重复提交已锁定`,
      });
      return;
    }

    // Read-only reconciliation flow (Review point 8: NEVER create another mutation request for reconciliation!)
    if (action === 'reconcile') {
      // Review 3 Item 7: A task with deliveryStatus=unknown from backend has no local operation yet.
      // Refresh task/receipt via read-only transport in this case, keep unknown if no new receipt, report checked status.
      if (!currentOp) {
        try {
          const refreshed = await transport.getTask(targetTaskId);
          if (activeTaskIdRef.current === targetTaskId) {
            setActiveTask(refreshed);
          }
          await loadTasks();
          if (refreshed.deliveryStatus === 'unknown') {
            addToast({
              type: 'info',
              message: `已核对任务 [${targetTaskId}]：送达状态暂未更新，仍为未知状态`,
            });
          } else {
            addToast({
              type: 'success',
              message: `已核对任务 [${targetTaskId}]：送达状态已刷新为 [${refreshed.deliveryStatus}]`,
            });
          }
        } catch (err: any) {
          addToast({
            type: 'error',
            message: `核对状态失败：${err.message || '网络连接异常'}`,
          });
        }
        return;
      }

      const reconcileId = currentOp.opId || currentOp.requestId;
      setTaskOperation(targetTaskId, {
        ...currentOp,
        status: 'pending',
        message: `正在核对操作 [${reconcileId}] 的最新状态...`,
        timestamp: new Date().toISOString(),
      });

      try {
        const op = await transport.getOperation(reconcileId);
        setTaskOperation(targetTaskId, {
          opId: op.id,
          requestId: currentOp.requestId,
          action: op.actionType || currentOp.action,
          status: op.status,
          turnId: currentOp.turnId,
          message: op.message,
          timestamp: new Date().toISOString(),
        });

        if (op.status === 'confirmed') {
          addToast({ type: 'success', message: `操作核对成功已确认生效：${op.message}` });
          if (activeTaskIdRef.current === targetTaskId) {
            const refreshed = await transport.getTask(targetTaskId);
            if (activeTaskIdRef.current === targetTaskId) {
              setActiveTask(refreshed);
            }
          }
          await loadTasks();
        } else if (op.status === 'rejected') {
          addToast({ type: 'error', message: `操作已被拒绝：${op.message}` });
        } else if (op.status === 'unknown') {
          addToast({ type: 'warn', message: '操作回执仍未就绪或状态未知，已继续保持挂起保护' });
        } else {
          pollOperationStatus(targetTaskId, op.id, 0);
        }
      } catch (err: any) {
        setTaskOperation(targetTaskId, {
          ...currentOp,
          status: 'unknown',
          message: `核对查询失败 (${err.message || '网络连接异常'})，状态保持未知保护`,
          timestamp: new Date().toISOString(),
        });
        addToast({ type: 'error', message: `核对状态失败：${err.message || '网络连接异常'}` });
      }
      return;
    }

    // Generate client requestId BEFORE sending (Review point 8)
    const clientRequestId = `req-act-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    // Use actual activeTurnId from API or omit when absent; rawMessageId is NOT turnId!
    const turnId = activeTask.activeTurnId;

    setTaskOperation(targetTaskId, {
      opId: clientRequestId,
      requestId: clientRequestId,
      action,
      status: 'pending',
      turnId,
      message: '正在向执行器提交操作申请...',
      timestamp: new Date().toISOString(),
    });

    try {
      const op = await transport.executeTaskAction(
        targetTaskId,
        action,
        activeTask.version,
        {
          text: payloadText,
          turnId,
          requestId: clientRequestId,
        }
      );

      setTaskOperation(targetTaskId, {
        opId: op.id,
        requestId: clientRequestId,
        action,
        status: op.status,
        turnId,
        message: op.message,
        timestamp: new Date().toISOString(),
      });

      addToast({
        type: 'info',
        message: `操作请求已受理 [${op.id}]，正在等待确认...`,
      });

      pollOperationStatus(targetTaskId, op.id, 0);
    } catch (err: any) {
      // Explicit 4xx rejection can unblock; network loss or 5xx keeps unknown!
      if (err.status && err.status >= 400 && err.status < 500) {
        setTaskOperation(targetTaskId, {
          opId: clientRequestId,
          requestId: clientRequestId,
          action,
          status: 'rejected',
          turnId,
          message: err.message || '操作请求被明确拒绝',
          timestamp: new Date().toISOString(),
        });
        addToast({
          type: 'error',
          message: `操作被拒绝：${err.message || '请求参数或版本冲突'}`,
        });
      } else {
        setTaskOperation(targetTaskId, {
          opId: clientRequestId,
          requestId: clientRequestId,
          action,
          status: 'unknown',
          turnId,
          message: `网络超时或服务异常（${err.message || '回执不可达'}）。单号 ${clientRequestId} 已受理但回执丢失，状态保持未知保护。请点击“核对状态”进行只读核对。`,
          timestamp: new Date().toISOString(),
        });
        addToast({
          type: 'warn',
          message: '操作提交后网络中断，结果暂时未知。已自动锁定防重复提交，请核对状态。',
        });
      }
    }
  };

  const activeTaskOp = activeTask ? taskOperations[activeTask.id] : null;
  const isActionPending = activeTaskOp?.status === 'pending';
  const isActionUnknown = activeTaskOp?.status === 'unknown';

  return (
    <div className="space-y-4 pb-12" data-testid="tasks-container">
      {/* Top Header & Search/Filter Controls */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-console-800 pb-4">
        <div>
          <h2 className="text-xl font-semibold text-console-100 tracking-tight">任务</h2>
          <p className="text-xs text-console-400 mt-0.5">
            查看任务运行状态、执行结果与 QQ 送达情况
          </p>
        </div>

        <Button size="sm" variant="outline" onClick={() => loadTasks()} disabled={loading}>
          <RefreshCw className={`w-3.5 h-3.5 mr-1 ${loading ? 'animate-spin' : ''}`} />
          刷新任务
        </Button>
      </div>

      <p className={`text-xs ${refreshError ? 'text-amber-300' : 'text-console-500'}`} data-testid="task-refresh-status" role="status">
        {refreshError ? '更新暂时失败，保留上次数据；稍后自动重试。' : '每 5 秒自动更新，后台标签页暂停。'}
        {lastRefreshedAt && ` 上次更新 ${new Date(lastRefreshedAt).toLocaleTimeString('zh-CN')}。`}
      </p>

      {hasMoreTasks && <p className="text-xs text-amber-300" data-testid="task-list-limit" role="status">
        当前显示最近 {tasks.length} 条匹配任务；还有更早的记录。搜索和筛选会查询全部历史，可缩小范围继续查找。
      </p>}

      {taskFilter.taskGroup && taskFilter.taskGroup !== 'all' && <div className="flex flex-wrap items-center gap-3 text-xs text-console-300" data-testid="task-group-filter">
        <span>{taskFilter.taskGroup === 'active' ? '活跃任务：包含待执行、运行、等待补充、受阻及待审批等未结束状态' : '待人工介入：包含受阻、失败、待审批，以及最终答复送达异常的任务'}</span>
        <Button size="sm" variant="ghost" aria-label="清除任务分组" onClick={() => setTaskFilter({ ...taskFilter, taskGroup: undefined })}>清除分组</Button>
      </div>}

      {/* Filter Bar */}
      <div className="grid grid-cols-1 sm:grid-cols-3 lg:grid-cols-4 gap-2 bg-console-900 p-3 rounded-lg border border-console-800">
        <div className="relative">
          <label htmlFor="tasks-filter-query" className="sr-only">搜索任务</label>
          <Search className="w-3.5 h-3.5 text-console-500 absolute left-3 top-2.5" />
          <input
            id="tasks-filter-query"
            type="text"
            placeholder="搜索任务 ID、目标或发起人..."
            value={filterQuery}
            onChange={(e) => {
              setFilterQuery(e.target.value);
              setTaskFilter({
                taskGroup: taskFilter.taskGroup,
                query: e.target.value,
                executionStatus: statusFilter === 'all' ? undefined : (statusFilter as any),
                deliveryStatus: deliveryFilter === 'all' ? undefined : (deliveryFilter as any),
              });
            }}
            className="w-full pl-8 pr-3 py-1.5 bg-console-950 border border-console-700 rounded text-xs text-console-200 placeholder:text-console-500 focus:border-accent focus:outline-none"
          />
        </div>

        <div>
          <label htmlFor="tasks-status-filter" className="sr-only">运行状态</label>
          <select
            id="tasks-status-filter"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setTaskFilter({
                taskGroup: taskFilter.taskGroup,
                query: filterQuery,
                executionStatus: e.target.value === 'all' ? undefined : (e.target.value as any),
                deliveryStatus: deliveryFilter === 'all' ? undefined : (deliveryFilter as any),
              });
            }}
            className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-xs text-console-200 focus:border-accent focus:outline-none"
          >
            <option value="all">全部运行状态</option>
            <option value="pending">待执行</option>
            <option value="running">运行中</option>
            <option value="waiting">等待补充</option>
            <option value="blocked">执行受阻</option>
            <option value="recovering">恢复中</option>
            <option value="delegated">已委派</option>
            <option value="pending_approval">待人工审批</option>
            <option value="completed">已完成</option>
            <option value="stopped">已终止</option>
            <option value="failed">执行失败</option>
          </select>
        </div>

        <div>
          <label htmlFor="tasks-delivery-filter" className="sr-only">QQ 送达状态</label>
          <select
            id="tasks-delivery-filter"
            value={deliveryFilter}
            onChange={(e) => {
              setDeliveryFilter(e.target.value);
              setTaskFilter({
                taskGroup: taskFilter.taskGroup,
                query: filterQuery,
                executionStatus: statusFilter === 'all' ? undefined : (statusFilter as any),
                deliveryStatus: e.target.value === 'all' ? undefined : (e.target.value as any),
              });
            }}
            className="w-full bg-console-950 border border-console-700 rounded px-2.5 py-1.5 text-xs text-console-200 focus:border-accent focus:outline-none"
          >
            <option value="all">全部 QQ 送达状态</option>
            <option value="delivered">QQ 已送达</option>
            <option value="pending">正在投递</option>
            <option value="unknown">送达状态未知</option>
            <option value="failed">投递失败</option>
          </select>
        </div>

        <div className="flex items-center justify-end text-xs text-console-400 font-mono">
          {hasMoreTasks ? '已显示' : '共找到'} {tasks.length} 条记录
        </div>
      </div>

      {/* Task List Table (Desktop) / Cards (Mobile) */}
      {loading ? (
        <div className="p-12 text-center">
          <Loader2 className="w-6 h-6 animate-spin text-accent mx-auto mb-2" />
          <p className="text-xs text-console-400">加载任务列表中...</p>
        </div>
      ) : error ? (
        <EmptyState
          isError
          title="加载任务失败"
          description={error}
          actionLabel="重试"
          onAction={() => loadTasks()}
        />
      ) : tasks.length === 0 ? (
        <EmptyState
          title="未检索到符合条件的任务"
          description="尝试调整搜索关键词或过滤器选项"
          actionLabel="清除过滤"
          onAction={() => {
            setFilterQuery('');
            setStatusFilter('all');
            setDeliveryFilter('all');
            setTaskFilter({});
          }}
        />
      ) : (
        <>
          {/* Mobile Cards (Review 3 Item 5: readable compact cards without squeeze) */}
          <div className="block md:hidden space-y-2.5">
            {tasks.map((task) => (
              <div
                key={task.id}
                onClick={() => handleSelectTask(task.id)}
                className="bg-console-900 border border-console-800 rounded-lg p-3.5 hover:border-console-700 active:bg-console-850 cursor-pointer space-y-2"
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-semibold text-sky-400 text-xs">{task.id}</span>
                    <span className="text-console-400 text-[11px]">• {task.ownerName}</span>
                  </div>
                  <ChevronRight className="w-4 h-4 text-console-500" />
                </div>

                <div>
                  <div className="font-medium text-console-100 text-xs line-clamp-1">{task.title}</div>
                  <div className="text-console-400 text-[11px] line-clamp-2 mt-0.5">{task.originalGoal}</div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 pt-1">
                  <ExecutionStatusBadge status={task.executionStatus} />
                  <ResultStatusBadge status={task.resultStatus} />
                  <DeliveryStatusBadge status={task.deliveryStatus} />
                  {task.attachments.length > 0 && (
                    <span className="text-[10px] text-amber-400 flex items-center gap-0.5">
                      <ImageIcon className="w-3 h-3" />
                      {task.attachments.length} 图
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>

          {/* Desktop Table (Review 3 Item 5: prioritize title/goal width) */}
          <div className="hidden md:block border border-console-800 rounded-lg overflow-hidden bg-console-900">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs text-console-200 divide-y divide-console-800">
                <thead className="bg-console-950 text-console-400 font-mono uppercase text-[11px]">
                  <tr>
                    <th className="px-4 py-3 w-44">任务 ID / 发送人</th>
                    <th className="px-4 py-3 min-w-[260px]">原始目标与摘要</th>
                    <th className="px-4 py-3 w-40">Harness / 模型</th>
                    <th className="px-4 py-3 w-28">运行状态</th>
                    <th className="px-4 py-3 w-28">执行结果</th>
                    <th className="px-4 py-3 w-28">QQ 送达</th>
                    <th className="px-4 py-3 w-12 text-right">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-console-850">
                  {tasks.map((task) => (
                    <tr
                      key={task.id}
                      onClick={() => handleSelectTask(task.id)}
                      className="hover:bg-console-850/60 cursor-pointer transition-colors"
                    >
                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <div className="font-mono font-semibold text-sky-400">
                          {task.id}
                        </div>
                        <div className="text-console-400 text-[11px] mt-0.5">
                          {task.ownerName}
                        </div>
                        <div className="text-[10px] text-console-500 truncate max-w-[140px]">
                          {task.sourceName}
                        </div>
                      </td>

                      <td className="px-4 py-3.5">
                        <div className="font-medium text-console-100 line-clamp-1">
                          {task.title}
                        </div>
                        <div className="text-console-400 text-[11px] line-clamp-2 mt-0.5">
                          {task.originalGoal}
                        </div>
                        {task.attachments.length > 0 && (
                          <div className="flex items-center gap-1 text-[10px] text-amber-400 mt-1">
                            <ImageIcon className="w-3 h-3" />
                            <span>含 {task.attachments.length} 张图片附件</span>
                          </div>
                        )}
                      </td>

                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <div className="font-mono text-console-300">
                          {task.assignedHarness}
                        </div>
                        <div className="text-[10px] text-console-500 font-mono truncate max-w-[130px]">
                          {task.assignedModel}
                        </div>
                      </td>

                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <ExecutionStatusBadge status={task.executionStatus} />
                      </td>

                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <ResultStatusBadge status={task.resultStatus} />
                      </td>

                      <td className="px-4 py-3.5 whitespace-nowrap">
                        <DeliveryStatusBadge status={task.deliveryStatus} />
                      </td>

                      <td className="px-4 py-3.5 text-right whitespace-nowrap">
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            handleSelectTask(task.id);
                          }}
                          className="p-1.5 text-console-400 hover:text-content-strong rounded hover:bg-console-750"
                          title="查看任务详情"
                          aria-label={`查看任务 ${task.id} 详情`}
                        >
                          <ChevronRight className="w-4 h-4" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

          </div>
        </>
      )}

      {/* Task Detail Drawer */}
      <Drawer
        isOpen={!!activeTask}
        onClose={closeTaskDetail}
        title={activeTask ? `任务详情: ${activeTask.id}` : '任务详情'}
        width="xl"
      >
        {activeTask && (
          <div className="space-y-6">
            {/* Status Header Badges (Three independent dimensions) */}
            <div className="bg-console-950 p-4 rounded-lg border border-console-800 space-y-3">
              <div className="text-xs font-mono text-console-400">状态详情：</div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                <div className="bg-console-900 p-2.5 rounded border border-console-850">
                  <div className="text-[10px] text-console-500 font-mono mb-1">运行状态</div>
                  <ExecutionStatusBadge status={activeTask.executionStatus} />
                </div>
                <div className="bg-console-900 p-2.5 rounded border border-console-850">
                  <div className="text-[10px] text-console-500 font-mono mb-1">执行结果</div>
                  <ResultStatusBadge status={activeTask.resultStatus} />
                </div>
                <div className="bg-console-900 p-2.5 rounded border border-console-850">
                  <div className="text-[10px] text-console-500 font-mono mb-1">QQ 送达情况</div>
                  <DeliveryStatusBadge status={activeTask.deliveryStatus} />
                </div>
              </div>

              {activeTask.deliveryReceipt?.unknownReason && (
                <div className="p-2.5 rounded bg-amber-950/40 border border-amber-800/60 text-xs text-amber-200">
                  <span className="font-semibold">回执说明：</span>
                  {activeTask.deliveryReceipt.unknownReason}
                </div>
              )}
            </div>

            {/* Action Bar with Operation Lifecycle & Uncertainty Protection */}
            {detailRefreshError && <p role="status" className="text-xs text-amber-400">任务详情暂时无法更新，保留上次数据，稍后自动重试。</p>}
            {activeTask.diagnostic && <section className="p-4 rounded-lg border border-amber-800/60 bg-amber-950/30 space-y-2" data-testid="task-diagnostic">
              <h3 className="text-sm font-semibold text-console-100">{activeTask.diagnostic.summary}</h3>
              <p className="text-xs text-console-300 leading-relaxed">{activeTask.diagnostic.action}</p>
              <p className="text-[10px] font-mono text-console-500">{activeTask.diagnostic.code}</p>
            </section>}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2 p-3 bg-console-850 rounded-lg border border-console-750">
                <span className="text-xs font-medium text-console-300 mr-2">任务操作:</span>

                {activeTask.allowedActions.includes('approve') && (
                  <Button
                    size="sm"
                    variant="primary"
                    loading={isActionPending}
                    disabled={!canMutate || isActionPending || isActionUnknown}
                    disabledReason={
                      !canMutate
                        ? '无变更权限或未连接后端'
                        : isActionPending
                        ? '正在确认前序操作凭证'
                        : isActionUnknown
                        ? '前序操作状态未知，请先核对回执'
                        : undefined
                    }
                    onClick={() => handleAction('approve')}
                  >
                    <ThumbsUp className="w-3.5 h-3.5 mr-1" />
                    人工审批通过
                  </Button>
                )}

                {activeTask.allowedActions.includes('supplement') && (
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={!canMutate || isActionPending}
                    disabledReason={!canMutate ? '无变更权限' : undefined}
                    onClick={() => setShowSupplementModal(true)}
                  >
                    <Send className="w-3.5 h-3.5 mr-1" />
                    补充说明
                  </Button>
                )}

                {activeTask.allowedActions.includes('stop') && (
                  <Button
                    size="sm"
                    variant="danger"
                    loading={isActionPending}
                    disabled={!canMutate || isActionPending || isActionUnknown}
                    disabledReason={
                      !canMutate
                        ? '无变更权限'
                        : isActionUnknown
                        ? '状态未知，禁止重复操作'
                        : undefined
                    }
                    onClick={() => handleAction('stop')}
                  >
                    <StopCircle className="w-3.5 h-3.5 mr-1" />
                    终止任务
                  </Button>
                )}

                {(isActionUnknown || activeTask.allowedActions.includes('reconcile') || activeTask.deliveryStatus === 'unknown') && (
                  <Button
                    size="sm"
                    variant="outline"
                    loading={isActionPending}
                    onClick={() => handleAction('reconcile')}
                    title="核对上游送达与操作状态"
                  >
                    <RefreshCw className="w-3.5 h-3.5 mr-1" />
                    {activeTask.deliveryStatus === 'unknown' && !isActionUnknown ? '核对送达状态' : '核对状态'}
                  </Button>
                )}

                {/* Pause is disabled per architecture brief */}
                <Button
                  size="sm"
                  variant="outline"
                  disabled
                  disabledReason="当前执行器协议不支持暂停挂起，仅支持终止或补充追问"
                >
                  暂停 (暂不支持)
                </Button>
              </div>

              {/* Explicit Operation Feedback Banner */}
              {activeTaskOp && (
                <div
                  className={`p-3 rounded-lg border text-xs flex items-start gap-2.5 ${
                    activeTaskOp.status === 'confirmed'
                      ? 'bg-emerald-950/40 border-emerald-800/60 text-emerald-300'
                      : activeTaskOp.status === 'rejected'
                      ? 'bg-rose-950/40 border-rose-800/60 text-rose-300'
                      : activeTaskOp.status === 'pending'
                      ? 'bg-sky-950/40 border-sky-800/60 text-sky-300'
                      : 'bg-amber-950/40 border-amber-800/60 text-amber-300'
                  }`}
                >
                  <div className="mt-0.5">
                    {activeTaskOp.status === 'pending' ? (
                      <Loader2 className="w-4 h-4 animate-spin text-sky-400" />
                    ) : (
                      <RefreshCw className="w-4 h-4 text-amber-400" />
                    )}
                  </div>
                  <div className="flex-1 space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold">
                        {activeTaskOp.status === 'confirmed' && '操作已生效确认'}
                        {activeTaskOp.status === 'rejected' && '操作已被执行器拒绝'}
                        {activeTaskOp.status === 'pending' && '操作确认处理中...'}
                        {activeTaskOp.status === 'unknown' && '操作确认状态未知 (已自动挂起)'}
                      </span>
                      <span className="font-mono text-[10px] opacity-75">
                        单号: {activeTaskOp.opId}
                      </span>
                    </div>
                    <p className="opacity-90">{activeTaskOp.message}</p>
                    {activeTaskOp.status === 'unknown' && (
                      <div className="pt-1 text-[11px] text-amber-200">
                        提示：上游网络响应超时，可能已在后台执行。为防止重复产生副作用，系统已锁定此任务。请等待或点击上方「核对状态」进行只读状态核验。
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Task Overview Metadata */}
            <TaskTiming task={activeTask} />
            <div className="space-y-3">
              <h3 className="text-xs font-semibold text-console-400 uppercase tracking-wider">
                任务概览
              </h3>
              <div className="bg-console-950 p-4 rounded-lg border border-console-800 space-y-2 text-xs">
                <div>
                  <span className="text-console-500">任务标题：</span>
                  <span className="text-console-100 font-medium">{activeTask.title}</span>
                </div>
                <div>
                  <span className="text-console-500">需求陈述：</span>
                  <span className="text-console-200 leading-relaxed">{activeTask.originalGoal}</span>
                </div>
                <div className="grid grid-cols-2 gap-2 pt-2 border-t border-console-900 text-console-400">
                  <div>发起者: {activeTask.ownerName} ({activeTask.ownerId})</div>
                  <div>来源: {activeTask.sourceName}</div>
                  <div>指派 Harness: {activeTask.assignedHarness}</div>
                  <div>指派模型: {activeTask.assignedModel}</div>
                </div>
              </div>
            </div>

            {/* Four-Image Attachment Gallery */}
            {activeTask.attachments.length > 0 && (
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-semibold text-console-400 uppercase tracking-wider flex items-center gap-1.5">
                    <ImageIcon className="w-3.5 h-3.5 text-amber-400" />
                    附件图像 ({activeTask.attachments.length} 张)
                  </h3>
                  <span className="text-[11px] text-console-500 font-mono">
                    已建立多图上下文索引
                  </span>
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                  {activeTask.attachments.map((att, idx) => (
                    <div
                      key={att.id}
                      onClick={() => setPreviewImage(att)}
                      className="group relative rounded-lg border border-console-800 bg-console-950 p-2 cursor-pointer hover:border-accent transition-colors flex flex-col justify-between"
                    >
                      <div className="aspect-video bg-console-900 rounded overflow-hidden flex items-center justify-center border border-console-850">
                        {att.url.startsWith('data:image/svg') ? (
                          <img
                            src={att.url}
                            alt={att.name}
                            className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                          />
                        ) : (
                          <ImageIcon className="w-6 h-6 text-console-500" />
                        )}
                      </div>
                      <div className="mt-1.5 space-y-0.5">
                        <div className="text-[11px] font-mono text-console-200 truncate group-hover:text-accent">
                          {att.name}
                        </div>
                        <div className="text-[10px] text-console-500 flex items-center justify-between">
                          <span>图 {idx + 1}/4</span>
                          <span>{(att.sizeBytes / 1024).toFixed(0)} KB</span>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Execution / Tool Results & Output Artifacts */}
            {activeTask.outputArtifacts.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-xs font-semibold text-console-400 uppercase tracking-wider flex items-center gap-1.5">
                  <FileCode className="w-3.5 h-3.5 text-sky-400" />
                  执行产物与补丁
                </h3>
                <div className="border border-console-800 rounded-lg divide-y divide-console-850 bg-console-950">
                  {activeTask.outputArtifacts.map((art) => (
                    <div key={art.name} className="p-3 flex items-start justify-between gap-3 text-xs">
                      <div>
                        <div className="font-mono font-semibold text-console-200 flex items-center gap-2">
                          <FileText className="w-3.5 h-3.5 text-console-400" />
                          {art.name}
                          <Badge variant="neutral" size="sm">{art.type}</Badge>
                        </div>
                        <p className="text-console-400 text-[11px] mt-1">{art.summary}</p>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Conversation Messages */}
            <div className="space-y-2">
              <h3 className="text-xs font-semibold text-console-400 uppercase tracking-wider">
                消息记录 ({activeTask.messages.length})
              </h3>
              <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                {activeTask.messages.map((m) => (
                  <div
                    key={m.id}
                    className={`p-3 rounded-lg border text-xs leading-relaxed ${
                      m.senderRole === 'user'
                        ? 'bg-console-900 border-console-800'
                        : m.senderRole === 'executor'
                        ? 'bg-sky-950/20 border-sky-900/40 text-sky-200'
                        : 'bg-console-850 border-console-750'
                    }`}
                  >
                    <div className="flex items-center justify-between text-[11px] text-console-400 mb-1">
                      <span className="font-medium text-console-300">
                        {m.senderName} ({m.senderRole})
                      </span>
                      <span className="font-mono">
                        {new Date(m.timestamp).toLocaleTimeString('zh-CN')}
                      </span>
                    </div>
                    <div>{m.content}</div>
                  </div>
                ))}
              </div>
            </div>

            {/* Execution Events Timeline */}
            <div className="space-y-2">
              <h3 className="text-xs font-semibold text-console-400 uppercase tracking-wider">
                执行记录
              </h3>
              <div className="space-y-1.5 border-l border-console-800 pl-3 ml-1 text-xs">
                {activeTask.events.map((evt) => (
                  <div key={evt.id} className="relative py-1">
                    <span className="absolute -left-[17px] top-2 w-2 h-2 rounded-full bg-console-600" />
                    <div className="flex items-center gap-2 text-[11px] font-mono text-console-500">
                      <span>{new Date(evt.timestamp).toLocaleTimeString('zh-CN')}</span>
                      <span className="text-console-400 uppercase">[{evt.type}]</span>
                    </div>
                    <div className="text-console-300 mt-0.5">{evt.summary}</div>
                    {evt.detail && (
                      <div className="text-[11px] text-console-500 font-mono mt-0.5">
                        {evt.detail}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </Drawer>

      {/* Supplement Modal */}
      <Modal
        isOpen={showSupplementModal}
        onClose={() => setShowSupplementModal(false)}
        title="提交补充说明"
        maxWidth="md"
        footer={
          <>
            <Button variant="ghost" onClick={() => setShowSupplementModal(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={isActionPending}
              disabled={!supplementText.trim()}
              onClick={async () => {
                const text = supplementText;
                setShowSupplementModal(false);
                setSupplementText('');
                await handleAction('supplement', text);
              }}
            >
              提交说明
            </Button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <label htmlFor="supplement-textarea" className="text-console-300 block">
            管理员补充信息将以系统高优先级附加入执行器对话上下文：
          </label>
          <textarea
            id="supplement-textarea"
            value={supplementText}
            onChange={(e) => setSupplementText(e.target.value)}
            rows={4}
            placeholder="输入补充指令、修复要求或约束准则..."
            className="w-full bg-console-950 border border-console-700 rounded p-2.5 text-xs text-console-100 placeholder:text-console-500 focus:border-accent focus:outline-none"
          />
        </div>
      </Modal>

      {/* 4-Image Preview Modal */}
      <Modal
        isOpen={!!previewImage}
        onClose={() => setPreviewImage(null)}
        title={previewImage ? `附件查看: ${previewImage.name}` : '附件查看'}
        maxWidth="2xl"
      >
        {previewImage && (
          <div className="space-y-3">
            <div className="bg-black/60 rounded-lg p-2 flex items-center justify-center border border-console-800">
              <img
                src={previewImage.url}
                alt={previewImage.name}
                className="max-h-[55vh] max-w-full object-contain rounded"
              />
            </div>
            <div className="text-xs text-console-400 space-y-1">
              <div>说明: {previewImage.caption || '无说明'}</div>
              <div className="font-mono text-[11px] text-console-500">
                文件格式: {previewImage.mimeType} · 大小: {(previewImage.sizeBytes / 1024).toFixed(1)} KB
              </div>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
};
