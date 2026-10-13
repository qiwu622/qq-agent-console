import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useApp } from '../context/AppContext';
import { DeviceState, ExecutorNode } from '../types/device';
import {
  Monitor,
  Server,
  Clock,
  RefreshCw,
  Camera,
  Layers,
  Loader2,
} from 'lucide-react';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { EmptyState } from '../components/EmptyState';
import { useVisiblePolling } from '../hooks/useVisiblePolling';
import { DesktopMonitoringCard } from '../components/DesktopMonitoringCard';

export const DevicesView: React.FC = () => {
  const { transport, addToast, mode, bootstrap } = useApp();
  const [deviceState, setDeviceState] = useState<DeviceState | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastRefreshedAt, setLastRefreshedAt] = useState<string | null>(null);
  const [renewingLease, setRenewingLease] = useState(false);
  const [leaseOpStatus, setLeaseOpStatus] = useState<string | null>(null);
  const requestRef = useRef(0);
  const inFlightRef = useRef(false);
  const hasDataRef = useRef(false);

  const canOperateBridge = bootstrap?.capabilities.canOperateBridge ?? false;

  const loadData = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    const request = ++requestRef.current;
    if (!hasDataRef.current) setLoading(true);
    setRefreshing(true);
    try {
      const state = await transport.getDeviceState();
      if (request !== requestRef.current) return;
      hasDataRef.current = true;
      setDeviceState(state);
      setLastRefreshedAt(new Date().toISOString());
      setError(null);
    } catch (err: any) {
      if (request === requestRef.current) setError(err.message || '获取执行节点及设备状态失败');
    } finally {
      if (request === requestRef.current) {
        inFlightRef.current = false;
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [transport]);

  useEffect(() => {
    hasDataRef.current = false;
    setDeviceState(null);
    setLastRefreshedAt(null);
    setError(null);
    void loadData();
    return () => {
      // A response from a previous transport or departed page is no longer current.
      requestRef.current++;
      inFlightRef.current = false;
    };
  }, [loadData]);

  useVisiblePolling(loadData, !loading && !refreshing && mode === 'live', 15000);

  const handleRenewLease = async () => {
    if (!canOperateBridge || renewingLease || mode === 'live') return;
    setRenewingLease(true);
    try {
      const op = await transport.renewKeepAwakeLease(30);
      setLeaseOpStatus(op.status);
      if (op.status === 'confirmed') {
        addToast({
          type: 'success',
          message: op.message || '已成功续订保持唤醒租约 (+30分钟)',
        });
        await loadData();
        setRenewingLease(false);
      } else {
        addToast({
          type: 'warn',
          message: `租约操作已受理但回执未确认 [${op.status}]：${op.message || '等待执行桥核对'}`,
        });
        // Keep renewingLease active/locked on non-confirmed receipt to prevent repeat mutation
      }
    } catch (err: any) {
      addToast({
        type: 'error',
        message: err.message || '续订租约失败',
      });
      setRenewingLease(false);
    }
  };

  if (loading && !deviceState) {
    return (
      <div className="p-16 text-center">
        <Loader2 className="w-6 h-6 animate-spin text-accent mx-auto mb-2" />
        <p className="text-xs text-console-400">正在探活执行器拓扑与桌面网关...</p>
      </div>
    );
  }

  if (!deviceState) {
    return (
      <div className="p-6">
        <EmptyState
          isError
          title="加载设备与执行器失败"
          description={error || '无法与设备管理端点握手'}
          actionLabel="重试连接"
          onAction={loadData}
        />
      </div>
    );
  }

  const serverAdminNodes = deviceState.nodes.filter((n) => n.category === 'server_admin');
  const publicSlotNodes = deviceState.nodes.filter((n) => n.category === 'public_slot');
  const windowsBridgeNodes = deviceState.nodes.filter((n) => n.category === 'windows_bridge');

  const renderNodeCard = (node: ExecutorNode) => {
    let statusBadge = <Badge variant="success">正常 (healthy)</Badge>;
    if (node.status === 'warning') statusBadge = <Badge variant="warning">需要关注 (warning)</Badge>;
    if (node.status === 'stale') statusBadge = <Badge variant="warning">样本过旧 (stale)</Badge>;
    if (node.status === 'offline') statusBadge = <Badge variant="danger">离线 (offline)</Badge>;
    if (node.status === 'unknown') statusBadge = <Badge variant="neutral">状态未知 (unknown)</Badge>;

    return (
      <div
        key={node.id}
        className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3 hover:border-console-700 transition-colors"
      >
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <h4 className="text-sm font-semibold text-console-100">{node.name}</h4>
              <span className="text-[11px] font-mono text-console-500">{node.id}</span>
            </div>
            <div className="text-xs text-console-400 mt-0.5">{node.osInfo}</div>
          </div>
          {statusBadge}
        </div>

        <div className="grid grid-cols-2 gap-2 text-xs bg-console-950 p-2.5 rounded border border-console-850">
          <div>
            <span className="text-console-500 text-[11px]">主机 / 地址: </span>
            <span className="font-mono text-console-300">{node.ipAddress}</span>
          </div>
          <div>
            <span className="text-console-500 text-[11px]">并发负载: </span>
            <span className="font-mono text-sky-400">
              {node.activeSessions} / {node.maxConcurrency}
            </span>
          </div>
          <div className="col-span-2">
            <span className="text-console-500 text-[11px]">绑定工程: </span>
            <span className="font-mono text-console-200">
              {node.currentProject || '无项目绑定（就绪状态）'}
            </span>
          </div>
        </div>

        <div>
          <div className="text-[10px] text-console-500 font-mono mb-1.5 uppercase">
            支持的能力标签 (Capabilities):
          </div>
          <div className="flex flex-wrap gap-1">
            {node.capabilities.map((cap) => (
              <span
                key={cap}
                className="px-1.5 py-0.5 rounded bg-console-800 text-console-300 text-[10px] font-mono border border-console-750"
              >
                {cap}
              </span>
            ))}
          </div>
        </div>

        <div className="text-[10px] text-console-500 font-mono flex items-center justify-between pt-2 border-t border-console-850">
          <span>上次探活: {new Date(node.lastSampleTime).toLocaleTimeString('zh-CN')}</span>
          <span>{node.version}</span>
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-6 pb-12" data-testid="devices-container">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-console-800 pb-4">
        <div>
          <h2 className="text-xl font-semibold text-console-100 tracking-tight">
            设备与执行器
          </h2>
          <p className="text-xs text-console-400 mt-0.5">
            区分服务端特权槽位、公共沙箱隔离槽位与 Windows 宿主桌面桥接
          </p>
        </div>

        <Button size="sm" variant="outline" loading={refreshing} onClick={loadData}>
          <RefreshCw className="w-3.5 h-3.5 mr-1" />
          探活刷新
        </Button>
      </div>

      <div
        role="status"
        data-testid="device-refresh-status"
        className={`text-xs rounded border px-3 py-2 ${error ? 'border-amber-700/40 bg-amber-950/10 text-amber-600' : 'border-console-800 bg-console-900 text-console-400'}`}
      >
        {error ? `刷新失败，保留上次数据；当前状态尚未核对。${error}` : mode === 'live' ? '页面可见时每 15 秒自动更新。' : '演示数据。'}
        {lastRefreshedAt && <span className="block mt-1">上次刷新：{new Date(lastRefreshedAt).toLocaleTimeString('zh-CN')}。节点探活时间以各卡片为准。</span>}
      </div>

      <DesktopMonitoringCard monitoring={deviceState.desktopMonitoring} stale={Boolean(error)} demo={mode === 'demo'} />

      {/* Monitor Keep-Awake Lease Card (Mandatory lease display, no power on/off) */}
      <div className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div className="flex items-center gap-2">
            <Monitor className="w-5 h-5 text-accent" />
            <div>
              <h3 className="text-sm font-semibold text-console-100">
                Windows 宿主屏幕与防休眠租约 (Keep-Awake Lease)
              </h3>
              <p className="text-xs text-console-400 mt-0.5">
                通过受控租约协议维持宿主物理机执行状态，严禁提供危险物理电源开关控制
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <Badge variant={deviceState.keepAwakeLease.known !== false && deviceState.keepAwakeLease.active ? 'success' : 'neutral'}>
              {deviceState.keepAwakeLease.known === false ? '租约状态未知' : deviceState.keepAwakeLease.active ? '租约生效中' : '租约已失效'}
            </Badge>
            <Button
              size="sm"
              variant="primary"
              loading={renewingLease}
              disabled={
                !canOperateBridge ||
                renewingLease ||
                mode === 'live' ||
                leaseOpStatus === 'pending' ||
                leaseOpStatus === 'unknown'
              }
              disabledReason={
                !canOperateBridge
                  ? '无执行桥操作权限'
                  : mode === 'live'
                  ? '生产环境尚未接入回执核对，当前禁用此操作'
                  : leaseOpStatus
                  ? `回执未决 [${leaseOpStatus}]，禁止重复提交`
                  : undefined
              }
              onClick={handleRenewLease}
            >
              <Clock className="w-3.5 h-3.5 mr-1" />
              续订租约 (+30分钟)
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs bg-console-950 p-3 rounded border border-console-850">
          <div>
            <div className="text-console-500 text-[11px]">剩余有效期</div>
            <div className="font-mono text-lg font-bold text-sky-400 mt-0.5" data-testid="lease-remaining">
              {deviceState.keepAwakeLease.known === false ? '未知' : `${deviceState.keepAwakeLease.remainingMinutes} 分钟`}
            </div>
          </div>
          <div>
            <div className="text-console-500 text-[11px]">租约单号 (Lease ID)</div>
            <div className="font-mono text-console-300 text-xs mt-1 truncate">
              {deviceState.keepAwakeLease.leaseId}
            </div>
          </div>
          <div>
            <div className="text-console-500 text-[11px]">持有人 (Holder)</div>
            <div className="font-mono text-console-300 text-xs mt-1">
              {deviceState.keepAwakeLease.holder}
            </div>
          </div>
          <div>
            <div className="text-console-500 text-[11px]">生效原因</div>
            <div className="text-console-300 text-xs mt-1 truncate">
              {deviceState.keepAwakeLease.reason}
            </div>
          </div>
        </div>
      </div>

      {/* Screenshot Area (Truthful Notice in Demo) */}
      <div className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Camera className="w-4 h-4 text-console-400" />
            <h3 className="text-sm font-semibold text-console-200">
              Windows Bridge 桌面实时截屏监控
            </h3>
          </div>
          <Badge variant="warning">真实性保证 · 绝不伪造截屏</Badge>
        </div>

        <div className="p-6 rounded border border-dashed border-console-750 bg-console-950 text-center space-y-2">
          <Camera className="w-8 h-8 text-console-600 mx-auto" />
          <div className="text-xs font-medium text-console-300">
            {deviceState.screenshotCapability.reason}
          </div>
          <p className="text-[11px] text-console-500 max-w-md mx-auto">
            {mode === 'demo'
              ? '当前为 Demo 演示仿真模式，所有截屏功能保持真实的“不可用”提示，不提供虚假桌面图片欺骗操作员。'
              : '生产环境需经由本地 Desktop Bridge 校验授权令牌后提供只读截屏流。'}
          </p>
        </div>
      </div>

      {/* Node Categories (Separated) */}
      {/* 1. Server Admin Slots */}
      <section className="space-y-3">
        <div className="flex items-center gap-2">
          <Server className="w-4 h-4 text-sky-400" />
          <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
            1. 服务端特权执行槽位 (Server Admin Slots)
          </h3>
          <span className="text-xs text-console-500">· 拥有 Docker 与沙箱高权权限</span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {serverAdminNodes.map(renderNodeCard)}
        </div>
      </section>

      {/* 2. Public Slots */}
      <section className="space-y-3">
        <div className="flex items-center gap-2">
          <Layers className="w-4 h-4 text-amber-400" />
          <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
            2. 公共隔离执行槽位 (Public Sandbox Slots)
          </h3>
          <span className="text-xs text-console-500">· 限制外网与写盘，面向群聊日常任务</span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {publicSlotNodes.map(renderNodeCard)}
        </div>
      </section>

      {/* 3. Windows Bridge */}
      <section className="space-y-3">
        <div className="flex items-center gap-2">
          <Monitor className="w-4 h-4 text-emerald-400" />
          <h3 className="text-sm font-semibold text-console-100 uppercase tracking-wider">
            3. Windows 宿主桌面桥接 (Host Desktop Bridge)
          </h3>
          <span className="text-xs text-console-500">· 本地命名管道 (Named Pipe) 通信</span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {windowsBridgeNodes.map(renderNodeCard)}
        </div>
      </section>
    </div>
  );
};
