import React from 'react';
import { Activity } from 'lucide-react';
import { Badge } from './Badge';
import { DesktopMonitoring, DesktopWatch } from '../types/device';

export const DesktopMonitoringCard: React.FC<{ monitoring?: DesktopMonitoring; stale?: boolean; demo?: boolean }> = ({ monitoring, stale = false, demo = false }) => {
  const available = monitoring?.available === true;
  const worker = available && !stale ? monitoring.workerState : 'unknown';
  const label = (row: DesktopWatch) => {
    if (row.state === 'watching') {
      if (worker === 'stopped') return '等待后台恢复';
      if (worker === 'unknown') return '状态待核对';
      return row.connectionUnconfirmed ? '等待连接恢复' : '监控中';
    }
    return { completed: '本轮已结束', failed: '工作受阻', interrupted: '工作已停止', cancelled: '工作已停止', stopped: '监控已关闭', expired: '监控已到期' }[row.state];
  };

  return (
    <section className="bg-console-900 border border-console-800 rounded-lg p-4 space-y-3" data-testid="desktop-monitoring" aria-labelledby="desktop-monitoring-title">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <h3 id="desktop-monitoring-title" className="flex items-center gap-2 text-sm font-semibold text-console-100">
          <Activity className="w-4 h-4 text-accent" />Codex 对话监控
        </h3>
        <Badge variant={worker === 'running' ? 'success' : worker === 'stopped' ? 'warning' : 'neutral'}>
          {worker === 'running' ? '后台运行中' : worker === 'stopped' ? '后台未运行' : '状态未核对'}
        </Badge>
      </div>
      {!available ? (
        <p className="text-xs text-console-400">{demo ? '演示模式未启用真实对话监控。' : monitoring?.message || '尚未取得监控记录；请刷新或在管理员私聊查询“桌面监控状态”。'}</p>
      ) : (
        <>
          <p className="text-xs text-console-400">已登记 {monitoring.total} 条对话。{monitoring.hasMore ? '优先显示有效监控及最近记录，本页最多 12 条。' : '监控登记与后台状态分别核对。'}</p>
          {worker === 'stopped' && <p className="text-xs text-amber-500">监控记录仍保留，后台恢复前不会自动续接。</p>}
          {monitoring.watches.length === 0 && <p className="text-xs text-console-400 py-3">暂无已登记的对话。</p>}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            {monitoring.watches.map(row => (
              <div key={row.id} data-testid={`desktop-watch-${row.id}`} className="min-w-0 rounded border border-console-800 bg-console-950 p-3 space-y-2">
                <div className="flex items-start justify-between gap-2 flex-wrap">
                  <h4 className="text-sm font-medium text-console-200 min-w-0 break-words [overflow-wrap:anywhere] flex-1">{row.title || '未命名对话'}</h4>
                  <Badge variant={row.state === 'watching' && worker === 'running' && !row.connectionUnconfirmed ? 'info' : row.state === 'failed' ? 'warning' : 'neutral'}>{label(row)}</Badge>
                </div>
                <p className="text-xs text-console-400">网络失败续接：{row.autoResume ? '已开启' : '未开启'} · 继续请求已确认 {row.resumeConfirmed} 次</p>
                {(row.resumeUnconfirmed > 0 || row.noticeUnconfirmed > 0) && (
                  <p className="text-xs text-amber-500">续接待核对 {row.resumeUnconfirmed} 次 · 通知待核对 {row.noticeUnconfirmed} 条；不会自动重复发送。</p>
                )}
                <p className="text-[11px] text-console-500">监控截止：{new Date(row.expiresAt).toLocaleString('zh-CN', { hour12: false })}</p>
                <p className="text-[11px] text-console-500">最近已确认通知记录：{row.lastNoticeAt ? new Date(row.lastNoticeAt).toLocaleString('zh-CN', { hour12: false }) : '暂无'}</p>
              </div>
            ))}
          </div>
        </>
      )}
      <p className="text-[11px] text-console-500 border-t border-console-800 pt-3">管理员私聊可发送“桌面监控状态”查询，发送“停止桌面监控”关闭监控。</p>
    </section>
  );
};
