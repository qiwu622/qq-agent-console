import React, { createContext, useContext, useState, useEffect, useMemo, useCallback, useRef } from 'react';
import { AppMode, Bootstrap, OperationStatus } from '../types/api';
import { Transport, MockTransport, HttpTransport } from '../api/transport';
import { TaskFilter, TaskExecutionStatus, TaskDeliveryStatus } from '../types/task';

export type NavigationTab =
  | 'workbench'
  | 'tasks'
  | 'conversations'
  | 'devices'
  | 'models'
  | 'knowledge'
  | 'system';

export interface ToastMessage {
  id: string;
  type: 'info' | 'success' | 'warn' | 'error';
  message: string;
  durationMs?: number;
}

export interface TaskOpState {
  opId: string;
  requestId: string;
  action: string;
  status: OperationStatus;
  turnId?: string;
  message: string;
  timestamp: string;
}

interface AppContextValue {
  mode: AppMode;
  setMode: (mode: AppMode) => void;
  activeTab: NavigationTab;
  setActiveTab: (tab: NavigationTab) => void;
  transport: Transport;
  bootstrap: Bootstrap | null;
  bootstrapLoading: boolean;
  bootstrapError: string | null;
  refreshBootstrap: () => Promise<void>;
  selectedTaskId: string | null;
  setSelectedTaskId: (taskId: string | null) => void;
  taskFilter: TaskFilter;
  setTaskFilter: (filter: TaskFilter) => void;
  openTaskDetail: (taskId: string) => void;
  taskOperations: Record<string, TaskOpState>;
  setTaskOperation: (taskId: string, op: TaskOpState) => void;
  toasts: ToastMessage[];
  addToast: (msg: Omit<ToastMessage, 'id'>) => void;
  removeToast: (id: string) => void;
}

const AppContext = createContext<AppContextValue | null>(null);

export const AppProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  // Read initial query params
  const getUrlState = (): {
    mode: AppMode;
    tab: NavigationTab;
    taskId: string | null;
    filters: TaskFilter;
  } => {
    const params = new URLSearchParams(window.location.search);
    const modeParam: AppMode = params.get('mode') === 'demo' ? 'demo' : 'live';
    const tabParam = params.get('tab') as NavigationTab;
    const validTabs: NavigationTab[] = [
      'workbench',
      'tasks',
      'conversations',
      'devices',
      'models',
      'knowledge',
      'system',
    ];
    const safeTab: NavigationTab = validTabs.includes(tabParam) ? tabParam : 'workbench';
    const taskParam = params.get('taskId') || null;
    const qParam = params.get('q') || undefined;
    const statusParam = (params.get('status') as TaskExecutionStatus) || undefined;
    const deliveryParam = (params.get('delivery') as TaskDeliveryStatus) || undefined;
    const group = params.get('taskGroup');

    return {
      mode: modeParam,
      tab: safeTab,
      taskId: taskParam,
      filters: {
        taskGroup: group === 'active' || group === 'action_required' ? group : undefined,
        query: qParam,
        executionStatus: statusParam,
        deliveryStatus: deliveryParam,
      },
    };
  };

  const initialUrl = getUrlState();
  const [mode, setModeState] = useState<AppMode>(initialUrl.mode);
  const [activeTab, setActiveTabState] = useState<NavigationTab>(initialUrl.tab);
  const [selectedTaskId, setSelectedTaskIdState] = useState<string | null>(initialUrl.taskId);
  const [taskFilter, setTaskFilterState] = useState<TaskFilter>(initialUrl.filters);
  const taskFilterRef = useRef(taskFilter);
  taskFilterRef.current = taskFilter;
  const [taskOperations, setTaskOperations] = useState<Record<string, TaskOpState>>({});
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  // Transports
  const mockTransport = useMemo(() => new MockTransport(), []);
  const httpTransport = useMemo(() => new HttpTransport(), []);
  const transport = mode === 'live' ? httpTransport : mockTransport;

  // Bootstrap state & stale-request counter
  const [bootstrap, setBootstrap] = useState<Bootstrap | null>(null);
  const [bootstrapLoading, setBootstrapLoading] = useState<boolean>(true);
  const [bootstrapError, setBootstrapError] = useState<string | null>(null);
  const bootstrapSeqRef = useRef<number>(0);

  // Sync URL query when navigation or task changes
  const updateUrl = useCallback(
    (
      newMode: AppMode,
      newTab: NavigationTab,
      newTaskId: string | null,
      filters: TaskFilter = {},
      usePush = true
    ) => {
      const url = new URL(window.location.href);
      if (newMode === 'live') {
        url.searchParams.set('mode', 'live');
      } else {
        url.searchParams.set('mode', 'demo');
      }

      if (newTab !== 'workbench') {
        url.searchParams.set('tab', newTab);
      } else {
        url.searchParams.delete('tab');
      }

      if (newTaskId) {
        url.searchParams.set('taskId', newTaskId);
      } else {
        url.searchParams.delete('taskId');
      }

      if (filters.query?.trim()) {
        url.searchParams.set('q', filters.query.trim());
      } else {
        url.searchParams.delete('q');
      }

      if (filters.executionStatus && filters.executionStatus !== 'all') {
        url.searchParams.set('status', filters.executionStatus);
      } else {
        url.searchParams.delete('status');
      }

      if (filters.deliveryStatus && filters.deliveryStatus !== 'all') {
        url.searchParams.set('delivery', filters.deliveryStatus);
      } else {
        url.searchParams.delete('delivery');
      }

      if (filters.taskGroup && filters.taskGroup !== 'all') url.searchParams.set('taskGroup', filters.taskGroup);
      else url.searchParams.delete('taskGroup');

      if (url.toString() === window.location.href) return;
      if (usePush) {
        window.history.pushState({}, '', url.toString());
      } else {
        window.history.replaceState({}, '', url.toString());
      }
    },
    []
  );

  const setActiveTab = useCallback(
    (tab: NavigationTab) => {
      setActiveTabState(tab);
      updateUrl(mode, tab, selectedTaskId, taskFilterRef.current, true);
    },
    [mode, selectedTaskId, taskFilter, updateUrl]
  );

  const setSelectedTaskId = useCallback(
    (taskId: string | null) => {
      setSelectedTaskIdState(taskId);
      // Loading a task selected by browser history must not append history again.
      const urlTaskId = new URLSearchParams(window.location.search).get('taskId') || null;
      if (urlTaskId !== taskId) updateUrl(mode, activeTab, taskId, taskFilter, true);
    },
    [mode, activeTab, taskFilter, updateUrl]
  );

  const openTaskDetail = useCallback(
    (taskId: string) => {
      setSelectedTaskIdState(taskId);
      setActiveTabState('tasks');
      updateUrl(mode, 'tasks', taskId, taskFilter, true);
    },
    [mode, taskFilter, updateUrl]
  );

  const setTaskFilter = useCallback(
    (filter: TaskFilter) => {
      taskFilterRef.current = filter;
      setTaskFilterState(filter);
      updateUrl(mode, activeTab, selectedTaskId, filter, false);
    },
    [mode, activeTab, selectedTaskId, updateUrl]
  );

  const setTaskOperation = useCallback((taskId: string, op: TaskOpState) => {
    setTaskOperations((prev) => ({
      ...prev,
      [taskId]: op,
    }));
  }, []);

  // Handle browser back/forward buttons (popstate)
  useEffect(() => {
    const handlePopState = () => {
      const state = getUrlState();
      setModeState(state.mode);
      setActiveTabState(state.tab);
      setSelectedTaskIdState(state.taskId);
      setTaskFilterState(state.filters);
      taskFilterRef.current = state.filters;
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  const addToast = useCallback((msg: Omit<ToastMessage, 'id'>) => {
    const id = `toast-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const newToast = { ...msg, id };
    setToasts((prev) => [...prev, newToast]);
    const timer = setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, msg.durationMs ?? 4000);
    return () => clearTimeout(timer);
  }, []);

  const removeToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  // Stale-response protected Bootstrap loader (Review point 1)
  const loadBootstrap = useCallback(async () => {
    const seq = ++bootstrapSeqRef.current;
    setBootstrapLoading(true);
    setBootstrapError(null);
    // Clear existing bootstrap immediately so live failure never retains demo data!
    setBootstrap(null);

    try {
      const data = await transport.getBootstrap();
      if (bootstrapSeqRef.current === seq) {
        setBootstrap(data);
      }
    } catch (err: any) {
      if (bootstrapSeqRef.current === seq) {
        setBootstrap(null);
        setBootstrapError(err.message || '加载系统启动上下文失败');
        if (err.status !== 401) addToast({
          type: 'error',
          message:
            mode === 'live'
              ? '无法连接后端服务 (/admin/api/v1/bootstrap)，已保持未授权断开状态'
              : '模拟数据启动失败',
        });
      }
    } finally {
      if (bootstrapSeqRef.current === seq) {
        setBootstrapLoading(false);
      }
    }
  }, [transport, mode, addToast]);

  useEffect(() => {
    loadBootstrap();
  }, [loadBootstrap]);

  useEffect(() => {
    const expired = () => { if (mode === 'live') void loadBootstrap(); };
    window.addEventListener('qq-auth-expired', expired);
    return () => window.removeEventListener('qq-auth-expired', expired);
  }, [mode, loadBootstrap]);

  const setMode = useCallback(
    (newMode: AppMode) => {
      setModeState(newMode);
      updateUrl(newMode, activeTab, selectedTaskId, taskFilter, true);

      addToast({
        type: 'info',
        message:
          newMode === 'live'
            ? '已切换至生产模式：调用 /admin/api/v1，若未连接将直接报错'
            : '已切换至演示模式：使用模拟数据，操作不会影响机器人',
      });
    },
    [activeTab, selectedTaskId, taskFilter, updateUrl, addToast]
  );

  return (
    <AppContext.Provider
      value={{
        mode,
        setMode,
        activeTab,
        setActiveTab,
        transport,
        bootstrap,
        bootstrapLoading,
        bootstrapError,
        refreshBootstrap: loadBootstrap,
        selectedTaskId,
        setSelectedTaskId,
        taskFilter,
        setTaskFilter,
        openTaskDetail,
        taskOperations,
        setTaskOperation,
        toasts,
        addToast,
        removeToast,
      }}
    >
      {children}
    </AppContext.Provider>
  );
};

export const useApp = () => {
  const context = useContext(AppContext);
  if (!context) {
    throw new Error('useApp must be used within an AppProvider');
  }
  return context;
};
