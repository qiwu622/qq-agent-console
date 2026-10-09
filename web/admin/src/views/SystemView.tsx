import React, { useState, useEffect, useCallback } from 'react';
import { useApp } from '../context/AppContext';
import { SystemInfo, SystemDiagnosticEvent, AuditLog } from '../types/system';
import {
  Activity,
  Terminal,
  AlertCircle,
  AlertTriangle,
  Info,
  ExternalLink,
  PowerOff,
  RefreshCw,
  Loader2,
  Lock,
} from 'lucide-react';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { EmptyState } from '../components/EmptyState';
import { ComponentHealthList } from '../components/ComponentHealthList';
import { QQLoginCard } from '../components/QQLoginCard';

export const SystemView: React.FC = () => {
  const { transport, openTaskDetail } = useApp();

  const [systemInfo, setSystemInfo] = useState<SystemInfo | null>(null);
  const [diagnostics, setDiagnostics] = useState<SystemDiagnosticEvent[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLog[]>([]);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Diagnostic filter
  const [diagFilter, setDiagFilter] = useState<'all' | 'error' | 'warn' | 'info'>('all');

  const loadSystem = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [sInfo, dEvents, aLogs] = await Promise.all([
        transport.getSystemInfo(),
        transport.getDiagnosticEvents(),
        transport.getAuditLogs(),
      ]);
      setSystemInfo(sInfo);
      setDiagnostics(dEvents);
      setAuditLogs(aLogs);
    } catch (err: any) {
      setError(err.message || '加载系统诊断与审计失败');
    } finally {
      setLoading(false);
    }
  }, [transport]);

  useEffect(() => {
    loadSystem();
  }, [loadSystem]);

  if (loading) {
    return (
      <div className="p-16 text-center">
        <Loader2 className="w-6 h-6 animate-spin text-accent mx-auto mb-2" />
        <p className="text-xs text-console-400">正在汇总系统诊断与审计日志...</p>
      </div>
    );
  }

  if (error || !systemInfo) {
    return (
      <div className="p-6">
        <EmptyState
          isError
          title="无法加载系统信息"
          description={error || '请核对系统管理端点状态'}
          actionLabel="重试"
          onAction={loadSystem}
        />
      </div>
    );
  }

  const filteredDiagnostics = diagnostics.filter((d) => {
    if (diagFilter === 'all') return true;
    return d.level === diagFilter;
  });

  return (
    <div className="space-y-6 pb-12" data-testid="system-container">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-console-800 pb-4">
        <div>
          <h2 className="text-xl font-semibold text-console-100 tracking-tight">
            系统
          </h2>
          <p className="text-xs text-console-400 mt-0.5">
            审查网关集成状态、任务诊断事件链路、操作审计追溯及版本备份概况
          </p>
        </div>

        <Button size="sm" variant="outline" onClick={loadSystem}>
          <RefreshCw className="w-3.5 h-3.5 mr-1" />
          刷新系统状态
        </Button>
      </div>

      {/* Top Cards: Version, Backup, Integration Status */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        {/* Version & Build Info */}
        <div className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-console-300">构建与版本元数据</span>
            <Badge variant="accent">Core {systemInfo.version}</Badge>
          </div>
          <div className="space-y-1 text-xs bg-console-950 p-2.5 rounded border border-console-850 font-mono">
            <div className="flex justify-between">
              <span className="text-console-500">Commit:</span>
              <span className="text-console-300">{systemInfo.commitHash}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-console-500">运行环境:</span>
              <span className="text-console-300">{systemInfo.nodeEnvironment}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-console-500">构建时间:</span>
              <span className="text-console-300">
                {systemInfo.buildTime ? new Date(systemInfo.buildTime).toLocaleDateString('zh-CN') : '未记录'}
              </span>
            </div>
          </div>
        </div>

        {/* Integration Gateways */}
        <div className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-console-300">核心集成通道状态</span>
            <Badge variant="neutral">实时接口状态</Badge>
          </div>
          <div className="space-y-1.5 text-xs bg-console-950 p-2.5 rounded border border-console-850">
            <div className="flex items-center justify-between">
              <span className="text-console-400">QQ 网关长连接:</span>
              <Badge variant={systemInfo.integrations.qqGateway === 'connected' ? 'success' : 'warning'}>{systemInfo.integrations.qqGateway === 'unknown' ? '尚无遥测' : systemInfo.integrations.qqGateway}</Badge>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-console-400">Windows Desktop Bridge:</span>
              <Badge variant={systemInfo.integrations.windowsBridge === 'connected' ? 'success' : 'warning'}>{systemInfo.integrations.windowsBridge === 'unknown' ? '尚无遥测' : systemInfo.integrations.windowsBridge}</Badge>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-console-400">远程执行器集群:</span>
              <Badge variant={systemInfo.integrations.remoteExecutors === 'connected' ? 'success' : 'warning'}>{systemInfo.integrations.remoteExecutors}</Badge>
            </div>
          </div>
        </div>

        {/* Backup Status */}
        <div className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-console-300">冷备与容灾恢复</span>
            <Badge variant="info">{systemInfo.backup.autoBackupEnabled ? '自动快照已开启' : '部署时备份'}</Badge>
          </div>
          <div className="space-y-1 text-xs bg-console-950 p-2.5 rounded border border-console-850 font-mono">
            <div className="flex justify-between">
              <span className="text-console-500">上次快照:</span>
              <span className="text-console-300">
                {systemInfo.backup.lastBackupTime ? new Date(systemInfo.backup.lastBackupTime).toLocaleString('zh-CN') : '未记录'}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-console-500">归档大小:</span>
              <span className="text-console-300">
                {(systemInfo.backup.backupSizeBytes / (1024 * 1024)).toFixed(1)} MB
              </span>
            </div>
            <div className="truncate text-console-400 text-[10px] mt-1">
              目标: {systemInfo.backup.destination}
            </div>
          </div>
        </div>
      </div>

      <QQLoginCard />
      {systemInfo.componentHealth && <section className="space-y-3">
        <h3 className="text-sm font-semibold text-console-100">组件连接与检测证据</h3>
        <ComponentHealthList components={systemInfo.componentHealth} />
      </section>}

      {/* Unimplemented Server Maintenance Notice (Mandatory from brief) */}
      <div className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Lock className="w-4 h-4 text-amber-400" />
            <h3 className="text-sm font-semibold text-console-100">
              系统维护与服务控制策略 (Service Lifecycle Policy)
            </h3>
          </div>
          <Badge variant="warning">网页端禁发危险控制</Badge>
        </div>

        <div className="p-3 bg-console-950 rounded border border-console-800 text-xs text-console-300 space-y-2">
          <p className="leading-relaxed">
            <span className="font-semibold text-content-strong">架构边界说明：</span>
            本控制台面向 QQ 机器人运维、执行器分配与知识管理，<span className="text-amber-300">未开放网页端重启（Restart）或热升级（Upgrade）指令</span>。生产守护进程由宿主机 systemd / Docker Compose 统一管理，杜绝通过前端误操作造成控制台自身失联。
          </p>
          <div className="flex flex-wrap items-center gap-3 pt-2">
            <Button
              size="sm"
              variant="outline"
              disabled
              disabledReason="网页端未实现且禁止直接执行服务器重启，必须登录物理机终端执行 systemctl restart qq-agent"
            >
              <PowerOff className="w-3.5 h-3.5 mr-1" />
              重启核心服务 (未在 Web 开放)
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled
              disabledReason="版本更新须经由 Git 审查与 CI/CD 自动构建流程部署"
            >
              在线拉取更新 (由流水线负责)
            </Button>
          </div>
        </div>
      </div>

      {/* Diagnostic Events Linked to Tasks */}
      <section className="space-y-3">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div className="flex items-center gap-2">
            <Activity className="w-4 h-4 text-sky-400" />
            <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
              系统诊断事件流 (Diagnostic Events)
            </h3>
            <span className="text-xs text-console-500">· 关联具体任务链路</span>
          </div>

          <div className="flex rounded bg-console-900 p-0.5 text-[11px] font-medium border border-console-800">
            <button
              onClick={() => setDiagFilter('all')}
              className={`px-2.5 py-1 rounded ${
                diagFilter === 'all' ? 'bg-console-800 text-content-strong' : 'text-console-400'
              }`}
            >
              全部 ({diagnostics.length})
            </button>
            <button
              onClick={() => setDiagFilter('warn')}
              className={`px-2.5 py-1 rounded ${
                diagFilter === 'warn' ? 'bg-amber-950 text-amber-300' : 'text-console-400'
              }`}
            >
              警告
            </button>
            <button
              onClick={() => setDiagFilter('error')}
              className={`px-2.5 py-1 rounded ${
                diagFilter === 'error' ? 'bg-rose-950 text-rose-300' : 'text-console-400'
              }`}
            >
              错误
            </button>
          </div>
        </div>

        <div className="border border-console-800 rounded-lg overflow-hidden bg-console-900 divide-y divide-console-850">
          {filteredDiagnostics.map((evt) => {
            let icon = <Info className="w-4 h-4 text-sky-400 shrink-0" />;
            if (evt.level === 'warn') {
              icon = <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />;
            } else if (evt.level === 'error') {
              icon = <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />;
            }

            return (
              <div key={evt.id} className="p-3.5 flex flex-col sm:flex-row sm:items-start justify-between gap-2.5 sm:gap-4 text-xs">
                <div className="flex items-start gap-3 min-w-0 flex-1">
                  {icon}
                  <div className="space-y-1 min-w-0 flex-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-semibold text-console-200 break-words">{evt.message}</span>
                      <span className="font-mono text-[10px] text-console-500 bg-console-950 px-1.5 py-0.2 rounded border border-console-800">
                        {evt.component}
                      </span>
                    </div>
                    {evt.details && (
                      <div className="text-console-400 font-mono text-[11px] leading-relaxed break-all">
                        {evt.details}
                      </div>
                    )}
                  </div>
                </div>

                <div className="flex sm:flex-col items-center sm:items-end justify-between sm:justify-start gap-1 shrink-0 font-mono text-[11px] pt-1.5 sm:pt-0 border-t border-console-850/60 sm:border-0">
                  <span className="text-console-500">
                    {new Date(evt.timestamp).toLocaleTimeString('zh-CN')}
                  </span>
                  {evt.taskId && (
                    <button
                      onClick={() => openTaskDetail(evt.taskId!)}
                      className="text-accent hover:underline flex items-center gap-1"
                    >
                      关联: {evt.taskId} <ExternalLink className="w-2.5 h-2.5" />
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* Audit Logs Table */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Terminal className="w-4 h-4 text-emerald-400" />
            <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
              操作审计日志 (Audit Trail)
            </h3>
          </div>
          <span className="text-xs text-console-500 font-mono">近 24 小时记录</span>
        </div>

        <div className="border border-console-800 rounded-lg overflow-hidden bg-console-900">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs text-console-200 divide-y divide-console-800">
              <thead className="bg-console-950 text-console-400 font-mono uppercase text-[11px]">
                <tr>
                  <th className="px-4 py-2.5">审计单号 / 时间</th>
                  <th className="px-4 py-2.5">操作人 / 角色</th>
                  <th className="px-4 py-2.5">动作 (Action)</th>
                  <th className="px-4 py-2.5">目标资源</th>
                  <th className="px-4 py-2.5">IP 地址</th>
                  <th className="px-4 py-2.5 text-right">状态</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-console-850 font-mono">
                {auditLogs.map((log) => (
                  <tr key={log.id} className="hover:bg-console-850/60 transition-colors">
                    <td className="px-4 py-3 whitespace-nowrap">
                      <div className="text-console-300">{log.id}</div>
                      <div className="text-[10px] text-console-500">
                        {new Date(log.timestamp).toLocaleTimeString('zh-CN')}
                      </div>
                    </td>

                    <td className="px-4 py-3 whitespace-nowrap font-sans">
                      <div className="text-console-200">{log.actor}</div>
                      <div className="text-[10px] text-console-500 font-mono">{log.role}</div>
                    </td>

                    <td className="px-4 py-3 whitespace-nowrap text-sky-400 font-semibold">
                      {log.action}
                    </td>

                    <td className="px-4 py-3 whitespace-nowrap text-console-300">
                      {log.targetResource}
                    </td>

                    <td className="px-4 py-3 whitespace-nowrap text-console-500 text-[11px]">
                      {log.ipAddress}
                    </td>

                    <td className="px-4 py-3 whitespace-nowrap text-right">
                      <Badge variant={log.status === 'success' ? 'success' : 'danger'}>
                        {log.status === 'success' ? '成功' : '已拦截'}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  );
};
