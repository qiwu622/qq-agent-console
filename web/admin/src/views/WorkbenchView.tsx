import React, { useState, useEffect, useCallback } from 'react';
import { useApp } from '../context/AppContext';
import { OverviewData, ActionItem } from '../types/workbench';
import {
  AlertTriangle,
  Clock,
  ArrowRight,
  Search,
  CheckCircle2,
  Activity,
  Cpu,
  FileQuestion,
  Loader2,
} from 'lucide-react';
import { Badge, ExecutionStatusBadge, DeliveryStatusBadge } from '../components/Badge';
import { Button } from '../components/Button';
import { EmptyState } from '../components/EmptyState';

export const WorkbenchView: React.FC = () => {
  const { transport, openTaskDetail, setActiveTab, setTaskFilter } = useApp();
  const [data, setData] = useState<OverviewData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [quickQuery, setQuickQuery] = useState('');

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await transport.getOverview();
      setData(res);
    } catch (err: any) {
      setError(err.message || '获取工作台数据失败');
    } finally {
      setLoading(false);
    }
  }, [transport]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleActionClick = (action: ActionItem) => {
    if (action.taskId) {
      openTaskDetail(action.taskId);
    } else {
      setActiveTab('tasks');
    }
  };

  const handleFilterClick = (filterType: 'active' | 'action_required') => {
    if (filterType === 'active') {
      setTaskFilter({ executionStatus: 'running' });
    } else {
      setTaskFilter({ executionStatus: 'pending_approval' });
    }
    setActiveTab('tasks');
  };

  const handleQuickSearch = (e: React.FormEvent) => {
    e.preventDefault();
    if (!quickQuery.trim()) return;
    setTaskFilter({ query: quickQuery.trim() });
    setActiveTab('tasks');
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center p-16">
        <Loader2 className="w-8 h-8 animate-spin text-accent" />
        <span className="ml-3 text-sm text-console-300">正在同步工作台拓扑与健康矩阵...</span>
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="p-6">
        <EmptyState
          isError
          title="无法加载工作台数据"
          description={error || '请核对后端连通性或当前选定模式'}
          actionLabel="重新加载"
          onAction={loadData}
        />
      </div>
    );
  }

  return (
    <div className="space-y-6 pb-12" data-testid="workbench-container">
      {/* Top Welcome & Quick Search Bar */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-console-800 pb-4">
        <div>
          <h2 className="text-xl font-semibold text-console-100 tracking-tight">工作台</h2>
          <p className="text-xs text-console-400 mt-0.5">
            监控任务调度流水线、待处理人工介入、组件健康与执行器节点状态
          </p>
        </div>

        <form onSubmit={handleQuickSearch} className="flex items-center gap-2 max-w-sm w-full">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-console-400 absolute left-3 top-2.5 pointer-events-none" />
            <input
              type="text"
              value={quickQuery}
              onChange={(e) => setQuickQuery(e.target.value)}
              placeholder="快速检索任务 ID / 发送人 / 标题..."
              className="w-full bg-console-900 border border-console-700 rounded-md pl-9 pr-3 py-1.5 text-xs text-console-100 placeholder:text-console-500 focus:border-accent focus:outline-none"
            />
          </div>
          <Button type="submit" size="sm" variant="secondary">
            检索
          </Button>
        </form>
      </div>

      {/* Metrics & Action Required (Responsive ordering: Action items first on mobile 390x844 per Review 2 Item 7) */}
      <div className="flex flex-col space-y-6">
        {/* Priority 1 on Mobile: Action-Required Items Section */}
        <section className="order-1 md:order-2 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-amber-400" />
              <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
                待办人工介入项 (Action Required)
              </h3>
            </div>
            <span className="text-xs text-console-400 font-mono">共 {data.actionItems.length} 项需处理</span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {data.actionItems.map((item) => (
              <div
                key={item.id}
                className={`p-3.5 sm:p-4 rounded-lg border bg-console-900/90 flex flex-col justify-between gap-3 ${
                  item.severity === 'high'
                    ? 'border-amber-800/80 shadow-amber-950/20 shadow-sm'
                    : 'border-console-700'
                }`}
              >
                <div className="space-y-1.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Badge variant={item.severity === 'high' ? 'warning' : 'info'}>
                        {item.type === 'approval_required'
                          ? '高危人工审批'
                          : item.type === 'delivery_unknown'
                          ? 'QQ 送达未知'
                          : '异常介入'}
                      </Badge>
                      {item.taskId && (
                        <span className="text-xs font-mono text-console-400">
                          {item.taskId}
                        </span>
                      )}
                    </div>
                    <span className="text-[11px] text-console-500 font-mono">
                      {new Date(item.createdAt).toLocaleTimeString('zh-CN')}
                    </span>
                  </div>
                  <h4 className="text-sm font-medium text-console-100">{item.title}</h4>
                  <p className="text-xs text-console-400 leading-relaxed">{item.description}</p>
                </div>

                <div className="flex items-center justify-between pt-2 border-t border-console-800/80">
                  <span className="text-[11px] text-console-500">
                    {item.type === 'delivery_unknown' ? '禁止自动重发任务' : '需要确认后恢复分发'}
                  </span>
                  <Button
                    size="sm"
                    variant={item.severity === 'high' ? 'primary' : 'secondary'}
                    onClick={() => handleActionClick(item)}
                  >
                    {item.actionLabel}
                    <ArrowRight className="w-3.5 h-3.5 ml-1" />
                  </Button>
                </div>
              </div>
            ))}
          </div>
        </section>

        {/* Priority 2 on Mobile (Priority 1 on Desktop): Metric Cards Grid */}
        <div className="order-2 md:order-1 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 sm:gap-3">
          <div
            onClick={() => handleFilterClick('active')}
            className="bg-console-900 border border-console-800 hover:border-console-600 rounded-lg p-3 sm:p-3.5 cursor-pointer transition-colors"
          >
            <div className="text-[10px] sm:text-[11px] font-medium text-console-400 uppercase tracking-wider">活跃任务</div>
            <div className="text-xl sm:text-2xl font-semibold font-mono text-sky-400 mt-0.5 sm:mt-1">{data.counts.activeTasks}</div>
            <div className="text-[10px] sm:text-[11px] text-console-500 mt-1 flex items-center gap-1">
              点击过滤 <ArrowRight className="w-3 h-3" />
            </div>
          </div>

          <div
            onClick={() => handleFilterClick('action_required')}
            className="bg-console-900 border border-console-800 hover:border-amber-700/60 rounded-lg p-3 sm:p-3.5 cursor-pointer transition-colors"
          >
            <div className="text-[10px] sm:text-[11px] font-medium text-console-400 uppercase tracking-wider">待人工介入</div>
            <div className="text-xl sm:text-2xl font-semibold font-mono text-amber-400 mt-0.5 sm:mt-1">{data.counts.actionRequired}</div>
            <div className="text-[10px] sm:text-[11px] text-amber-400/80 mt-1 flex items-center gap-1">
              审批核验 <ArrowRight className="w-3 h-3" />
            </div>
          </div>

          <div className="bg-console-900 border border-console-800 rounded-lg p-3 sm:p-3.5">
            <div className="text-[10px] sm:text-[11px] font-medium text-console-400 uppercase tracking-wider">今日累计调度</div>
            <div className="text-xl sm:text-2xl font-semibold font-mono text-console-200 mt-0.5 sm:mt-1">{data.counts.todayTasksTotal}</div>
            <div className="text-[10px] sm:text-[11px] text-console-500 mt-1">会话触发总数</div>
          </div>

          <div
            onClick={() => setActiveTab('conversations')}
            className="bg-console-900 border border-console-800 hover:border-console-600 rounded-lg p-3 sm:p-3.5 cursor-pointer transition-colors"
          >
            <div className="text-[10px] sm:text-[11px] font-medium text-console-400 uppercase tracking-wider">活跃群/私聊</div>
            <div className="text-xl sm:text-2xl font-semibold font-mono text-console-200 mt-0.5 sm:mt-1">{data.counts.activeConversations}</div>
            <div className="text-[10px] sm:text-[11px] text-console-500 mt-1 flex items-center gap-1">
              会话窗口 <ArrowRight className="w-3 h-3" />
            </div>
          </div>

          <div
            onClick={() => setActiveTab('models')}
            className="bg-console-900 border border-console-800 hover:border-console-600 rounded-lg p-3 sm:p-3.5 cursor-pointer transition-colors"
          >
            <div className="text-[10px] sm:text-[11px] font-medium text-console-400 uppercase tracking-wider">模型服务商</div>
            <div className="text-xl sm:text-2xl font-semibold font-mono text-console-200 mt-0.5 sm:mt-1">{data.counts.registeredProviders}</div>
            <div className="text-[10px] sm:text-[11px] text-console-500 mt-1 flex items-center gap-1">
              服务商配置 <ArrowRight className="w-3 h-3" />
            </div>
          </div>

          <div
            onClick={() => setActiveTab('devices')}
            className="bg-console-900 border border-console-800 hover:border-console-600 rounded-lg p-3 sm:p-3.5 cursor-pointer transition-colors"
          >
            <div className="text-[10px] sm:text-[11px] font-medium text-console-400 uppercase tracking-wider">就绪执行节点</div>
            <div className="text-xl sm:text-2xl font-semibold font-mono text-emerald-400 mt-0.5 sm:mt-1">{data.counts.healthyNodes}</div>
            <div className="text-[10px] sm:text-[11px] text-console-500 mt-1 flex items-center gap-1">
              Windows 桥 <ArrowRight className="w-3 h-3" />
            </div>
          </div>
        </div>
      </div>

      {/* Priority 2 & 3: Active Tasks & Component Health Matrix */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Active Tasks (7 Cols) */}
        <section className="lg:col-span-7 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Activity className="w-4 h-4 text-sky-400" />
              <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
                当前活跃任务
              </h3>
            </div>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setActiveTab('tasks')}
              className="text-xs text-accent"
            >
              查看所有任务清单 <ArrowRight className="w-3.5 h-3.5 ml-1" />
            </Button>
          </div>

          <div className="space-y-2">
            {data.activeTasks.length === 0 ? (
              <div className="p-6 text-center text-xs text-console-500 border border-console-800 rounded-lg">
                当前无运行中或待审批的任务
              </div>
            ) : (
              data.activeTasks.map((task) => (
                <div
                  key={task.id}
                  onClick={() => openTaskDetail(task.id)}
                  className="p-3.5 rounded-lg border border-console-800 bg-console-900 hover:border-console-700 cursor-pointer transition-colors space-y-2"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-xs font-semibold text-sky-400">
                          {task.id}
                        </span>
                        <span className="text-xs text-console-400">· {task.ownerName}</span>
                      </div>
                      <h4 className="text-sm font-medium text-console-200 line-clamp-1">
                        {task.title}
                      </h4>
                    </div>
                    <ExecutionStatusBadge status={task.executionStatus} />
                  </div>

                  <div className="flex items-center justify-between text-xs text-console-400 pt-1 border-t border-console-850">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-console-400 bg-console-800 px-1.5 py-0.5 rounded text-[11px]">
                        {task.assignedHarness}
                      </span>
                      <span className="truncate max-w-[180px] text-console-400 text-[11px]">
                        {task.sourceName}
                      </span>
                    </div>
                    <DeliveryStatusBadge status={task.deliveryStatus} />
                  </div>
                </div>
              ))
            )}
          </div>
        </section>

        {/* Component Health & Last Sample Freshness (5 Cols) */}
        <section className="lg:col-span-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Cpu className="w-4 h-4 text-emerald-400" />
              <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
                核心组件与服务健康
              </h3>
            </div>
            <span className="text-[11px] text-console-500 font-mono">
              观测时间: {new Date(data.observedAt).toLocaleTimeString('zh-CN')}
            </span>
          </div>

          <div className="border border-console-800 rounded-lg bg-console-900 divide-y divide-console-850">
            {data.componentHealth.map((comp) => {
              let statusIcon = <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />;
              let statusText = '正常 (healthy)';
              if (comp.status === 'warning') {
                statusIcon = <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />;
                statusText = '异常警告 (warning)';
              } else if (comp.status === 'unknown') {
                statusIcon = <FileQuestion className="w-4 h-4 text-console-500 shrink-0" />;
                statusText = '未接入/未知 (unknown)';
              } else if (comp.status === 'stale') {
                statusIcon = <Clock className="w-4 h-4 text-amber-500 shrink-0" />;
                statusText = '样本过旧 (stale)';
              }

              return (
                <div key={comp.name} className="p-3 space-y-1">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      {statusIcon}
                      <span className="text-xs font-semibold text-console-200">
                        {comp.name}
                      </span>
                    </div>
                    <span className="text-[11px] font-mono text-console-400">
                      {statusText}
                    </span>
                  </div>
                  <p className="text-xs text-console-400 pl-6">{comp.summary}</p>
                  <div className="pl-6 text-[10px] text-console-500 font-mono flex items-center justify-between">
                    <span>上次心跳: {new Date(comp.lastCheckTime).toLocaleTimeString('zh-CN')}</span>
                    {comp.metrics && (
                      <span>指标: {JSON.stringify(comp.metrics).replace(/[{"}]/g, '')}</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </div>
    </div>
  );
};
